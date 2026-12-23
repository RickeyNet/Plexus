"""Ipam persistence helpers.

Split out of routes/database.py; star re-exported there so the
``routes.database`` facade keeps its full public surface.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from netcontrol import ipam_reach
from netcontrol.integrations.cloud_addresses import ADDRESS_HOLDER_TYPES, held_addresses
from netcontrol.integrations.cloud_alerts import utc_text
from netcontrol.integrations.dhcp_pools import FREE_LEASE_STATES, usable_span
from netcontrol.integrations.meraki.clients import search_entry as _meraki_client_entry
from netcontrol.integrations.pathtrace.route_tables import interface_key
from netcontrol.ipam_forecast import FORECAST_LOOKBACK_DAYS, FORECAST_MIN_POINTS, forecast_to_target, in_use_pct
from netcontrol.ipam_model import GLOBAL_NAMESPACE_ID, OVERLAP_CHECKED_KINDS
from netcontrol.prefix_index import PrefixIndex

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    _safe_dynamic_update,
    _time_compare,
    row_to_dict,
    rows_to_list,
)
from routes.db.change_events import tracks_changes
from routes.db.like import like_contains, search_clause
from routes.db.network_objects import ensure_vrfs

__all__ = [
    "find_subnet_overlaps",
    "get_ipam_overview",
    "list_ipam_cloud_networks",
    "get_ipam_subnet_detail",
    "get_seen_addresses",
    "get_meraki_client_location",
    "list_ipam_known_subnets",
    "list_ipam_sources",
    "create_ipam_source",
    "get_ipam_source",
    "get_ipam_source_auth_config",
    "update_ipam_source",
    "delete_ipam_source",
    "replace_ipam_source_snapshot",
    "set_ipam_source_sync_status",
    "list_ipam_reservations",
    "create_ipam_reservation",
    "delete_ipam_reservation",
    "get_or_create_builtin_ipam_source",
    "create_ipam_prefix",
    "get_ipam_prefix",
    "delete_ipam_prefix",
    "update_ipam_prefix",
    "update_ipam_allocation",
    "get_ipam_allocation",
    "create_local_ipam_allocation",
    "delete_ipam_allocation",
    "list_ipam_allocations_for_source",
    "list_ipam_allocation_records",
    "list_reclaimable_allocations",
    "seen_days_kept",
    "list_ipam_prefix_records",
    "allocate_next_ip",
    "get_pending_allocation",
    "list_pending_allocations",
    "update_pending_allocation_state",
    "expire_stale_pending_allocations",
    "pending_allocation_expired",
    "record_ip_assignment",
    "record_ip_release",
    "get_ip_history",
    "find_ip_owner_at",
    "list_ip_history_for_hostname",
    "snapshot_subnet_utilization",
    "snapshot_all_subnet_utilization",
    "capture_subnet_utilization",
    "list_subnet_utilization",
    "list_subnet_utilization_points",
    "list_subnet_gateways",
    "list_ipam_subnet_alerts",
    "save_ipam_subnet_alerts",
    "prune_ip_history",
    "prune_subnet_utilization",
    "generate_ipam_utilization_report_data",
    "generate_ipam_forecast_report_data",
    "generate_ipam_history_report_data",
    "create_reconciliation_run",
    "finalize_reconciliation_run",
    "record_reconciliation_diffs",
    "list_reconciliation_runs",
    "list_reconciliation_diffs",
    "get_reconciliation_diff",
    "mark_reconciliation_diff_resolved",
    "list_dhcp_servers",
    "get_dhcp_server",
    "create_dhcp_server",
    "update_dhcp_server",
    "delete_dhcp_server",
    "get_dhcp_server_auth_config",
    "replace_dhcp_server_snapshot",
    "set_dhcp_server_sync_status",
    "list_dhcp_scopes",
    "list_dhcp_leases",
    "count_dhcp_leases",
]

# ═════════════════════════════════════════════════════════════════════════════
# IPAM - Lightweight IP Address Management
# ═════════════════════════════════════════════════════════════════════════════


def _group_ids_condition(column: str, group_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]]:
    """``routes.db.inventory.group_ids_condition``, imported when called
    (that module imports this one at load time)."""
    from routes.db.inventory import group_ids_condition

    return group_ids_condition(column, group_ids)


def _infer_subnet(ip_str: str) -> str | None:
    """Infer network CIDR from a host IP string.

    Handles both notated (10.0.0.1/24) and plain (10.0.0.1) forms.
    Plain IPv4 defaults to /24; plain IPv6 defaults to /64.
    Returns canonical network string (e.g. "10.0.0.0/24") or None on error.
    """
    if not ip_str:
        return None
    ip_str = ip_str.strip()
    try:
        if "/" in ip_str:
            return str(ipaddress.ip_interface(ip_str).network)
        return _guess_subnet(ipaddress.ip_address(ip_str))
    except ValueError:
        return None


def _guess_subnet(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """The /24 (IPv4) or /64 (IPv6) guessed for an address no subnet holds."""
    if addr.version == 4:
        # The /24 straight from the address bytes: the same text as
        # ip_network(...) gives, without building and printing one per
        # inventory host.
        a, b, c, _ = addr.packed
        return f"{a}.{b}.{c}.0/24"
    return str(ipaddress.ip_network(f"{addr}/64", strict=False))


def _vrf_of(row: dict, column: str = "vrf_name") -> str:
    """The VRF a row is in: its VRF column (``hosts.vrf_name``,
    ``interface_addresses.vrf_name``, ``ipam_allocations.vrf_name``,
    ``ipam_pending_allocations.vrf_name``, ``arp_table.vrf``) trimmed; ""
    (or NULL) is the global table. A host is in the VRF its record names.
    The overview, the subnet detail and next-IP decide a row's VRF here."""
    return str(row.get(column) or "").strip()


def _in_vrf(row: dict, vrf: str | None, column: str = "vrf_name") -> bool:
    """Whether a row is in ``vrf`` (``_vrf_of``; ``None``: any VRF)."""
    return vrf is None or _vrf_of(row, column) == vrf


def _ip_in_reservation(addr: ipaddress.IPv4Address | ipaddress.IPv6Address, rsv: dict) -> bool:
    """Return True if *addr* falls within the reservation IP range."""
    try:
        start = ipaddress.ip_address(rsv["start_ip"])
        end = ipaddress.ip_address(rsv["end_ip"])
        return start <= addr <= end
    except ValueError, KeyError:
        return False


# ── Addresses seen live on the network ───────────────────────────────────────
# An address is seen when an ARP or NDP table of an inventory device read it
# within SEEN_WINDOW_DAYS days (MAC tracking's arp_table, in the VRF of the
# row: "" is the global table), when a DHCP server reported a lease that
# holds it within that window (dhcp_leases, the rule of
# netcontrol.integrations.dhcp_pools.lease_holds_address), or when a Meraki
# collection listed a client with it that Meraki saw within that window
# (meraki_clients, whatever its status, as an ARP row: its IPv4 address and
# its global IPv6 address, each a sighting of its own), or when a cloud
# discovery within that window stored a resource that holds it
# (cloud_resources of netcontrol.integrations.cloud_addresses'
# ADDRESS_HOLDER_TYPES, whatever its status: the private addresses of an
# AWS or GCP instance, an Azure VM, their network interfaces, a NAT gateway,
# a firewall, a managed service's endpoints). A lease, a Meraki client and a
# cloud resource have no VRF and count as global. The overview, the subnet
# detail, the address context and the utilization snapshots count them
# alike, each address once however many rows, sources or spellings name it.
SEEN_WINDOW_DAYS = 7
_FREE_LEASE_STATES = tuple(sorted(FREE_LEASE_STATES))
_ARP_LIVE = "a.last_seen >= datetime('now', ? || ' days')"
_LEASE_LIVE = (
    "l.discovered_at >= datetime('now', ? || ' days')"
    f" AND lower(trim(l.state)) NOT IN ({', '.join('?' * len(_FREE_LEASE_STATES))})"
)
# meraki_clients.last_seen is UTC ``YYYY-MM-DD HH:MM:SS`` text (migration
# 0065), so a cutoff of that form compares as text (``_client_cutoff``) and
# the last_seen index narrows the rows; a client without an address is no
# sighting.
_CLIENT_LIVE = "c.last_seen >= ?"
_CLIENT_STAMP = "%Y-%m-%d %H:%M:%S"
# The address columns of a meraki_clients row, by IP version: Meraki's ``ip``
# and its global ``ip6`` (migration 0188, canonical text; never link-local).
_CLIENT_ADDRESS_COLUMNS = {4: "ip_address", 6: "ip6_address"}
# Only the cloud resources of a type that can hold an address are read.
# replace_cloud_discovery_snapshot rewrites an account's rows at every
# discovery with ``updated_at`` that discovery's ISO 8601 time
# (``2026-01-02T03:04:05.6+00:00``), so it is compared as a time
# (``_time_compare``), and a sighting's ``last_seen`` is it as ``utc_text``
# (``YYYY-MM-DD HH:MM:SS``, UTC), which sorts as text with the ARP, lease
# and Meraki times.
_CLOUD_HOLDER_MARKS = ", ".join("?" * len(ADDRESS_HOLDER_TYPES))

_Address = ipaddress.IPv4Address | ipaddress.IPv6Address
_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _address_pattern(net: _Network) -> str:
    """A LIKE pattern the text of every address of ``net`` matches, so a
    query of one subnet's seen addresses keeps few rows (``ipaddress`` still
    decides membership): the octets an IPv4 network fixes (``192.0.2.%`` for
    a /24), any IPv6 text (``%:%``: a compressed address has no fixed
    prefix)."""
    if net.version == 6:
        return "%:%"
    fixed: list[str] = []
    for first, last in zip(net.network_address.packed, net.broadcast_address.packed, strict=True):
        if first != last:
            break
        fixed.append(str(first))
    if len(fixed) == 4:
        return ".".join(fixed)
    return "".join(f"{octet}." for octet in fixed) + "%"


def _client_cutoff(days: int) -> str:
    """The oldest ``meraki_clients.last_seen`` of the last ``days`` days, in
    the column's own UTC text form."""
    return _days_ago(days).strftime(_CLIENT_STAMP)


def _json_address_pattern(net: _Network) -> str:
    """``_address_pattern`` of ``net`` inside JSON text (a cloud resource's
    ``metadata_json``), where an address is a quoted string: the rows it
    keeps hold an address that may be in ``net``."""
    pattern = _address_pattern(net)
    return f'%"{pattern}' + ("" if pattern.endswith("%") else '"%')


class _SeenQuery(NamedTuple):
    """The FROM tail (joins and WHERE) of one seen source's query, and its parameters."""

    sql: str
    params: tuple


class _SeenFilters(NamedTuple):
    """The query of each seen source for one caller (``_seen_filters``):
    live ARP rows (alias ``a``), DHCP leases (``l``), Meraki clients
    (``c``) and cloud resources (``cr``); ``None``: that source has none
    for the caller."""

    arp: _SeenQuery
    lease: _SeenQuery | None
    client: _SeenQuery | None
    cloud: _SeenQuery | None


def _seen_filters(
    group_ids: Iterable[int] | None,
    network: _Network | None,
    vrf: str | None = None,
    days: int = SEEN_WINDOW_DAYS,
) -> _SeenFilters:
    """The query of each source of the addresses seen in the last ``days``
    days (at most ``seen_days_kept``). ``group_ids`` (object
    scope; ``None``: every device) keeps the ARP rows of the devices in
    those inventory groups; a scoped caller sees no lease, no Meraki client
    and no cloud resource, since neither a DHCP server (scope model
    ``dhcp_server``), a Meraki organization nor a cloud account belongs to
    an inventory group. ``network`` narrows each by address text: the
    clients by the address column of its IP version
    (``_CLIENT_ADDRESS_COLUMNS``; without it a client with either address
    is read), the cloud resources by their metadata's text
    (``_json_address_pattern``). ``vrf`` (not ``None``) keeps the ARP rows
    of that VRF, and the leases, clients and cloud resources only when it
    is the global table ("")."""
    scope_sql, scope_params = _group_ids_condition("h.group_id", group_ids)
    arp_sql = (" JOIN hosts h ON h.id = a.host_id" if scope_sql else "") + " WHERE " + _ARP_LIVE
    window = f"-{int(days)}"
    arp_params: list = [window]
    lease_sql = " WHERE " + _LEASE_LIVE
    lease_params: list = [window, *_FREE_LEASE_STATES]
    client_sql = " WHERE " + _CLIENT_LIVE
    client_params: list = [_client_cutoff(days)]
    cloud_window, cloud_window_params = _time_compare("cr.updated_at", ">=", _days_ago(days))
    cloud_sql = f" WHERE lower(cr.resource_type) IN ({_CLOUD_HOLDER_MARKS}) AND {cloud_window}"
    cloud_params: list = [*ADDRESS_HOLDER_TYPES, *cloud_window_params]
    if network is None:
        client_sql += " AND (" + " OR ".join(f"c.{column} <> ''" for column in _CLIENT_ADDRESS_COLUMNS.values()) + ")"
    else:
        pattern = _address_pattern(network)
        arp_sql += " AND a.ip_address LIKE ?"
        arp_params.append(pattern)
        lease_sql += " AND l.address LIKE ?"
        lease_params.append(pattern)
        column = _CLIENT_ADDRESS_COLUMNS[network.version]
        client_sql += f" AND c.{column} <> '' AND c.{column} LIKE ?"
        client_params.append(pattern)
        cloud_sql += " AND cr.metadata_json LIKE ?"
        cloud_params.append(_json_address_pattern(network))
    if vrf is not None:
        arp_sql += " AND COALESCE(a.vrf, '') = ?"
        arp_params.append(vrf.strip())
    if scope_sql:
        arp_sql += f" AND {scope_sql}"
        arp_params.extend(scope_params)
    global_too = group_ids is None and (vrf is None or not vrf.strip())
    return _SeenFilters(
        arp=_SeenQuery(arp_sql, tuple(arp_params)),
        lease=_SeenQuery(lease_sql, tuple(lease_params)) if global_too else None,
        client=_SeenQuery(client_sql, tuple(client_params)) if global_too else None,
        cloud=_SeenQuery(cloud_sql, tuple(cloud_params)) if global_too else None,
    )


def _in_spans(value: int, spans: Iterable[tuple[int, int]]) -> bool:
    """Whether the integer address ``value`` is in one of the inclusive ranges ``spans``."""
    return any(first <= value <= last for first, last in spans)


def _parse_address(text: object, network: _Network | None = None) -> _Address | None:
    """The address ``text`` names (``None``: none, or outside ``network``)."""
    try:
        addr = ipaddress.ip_address(str(text or "").strip())
    except ValueError:
        return None
    if network is not None and (addr.version != network.version or addr not in network):
        return None
    return addr


async def _seen_addresses(
    db,
    *,
    group_ids: Iterable[int] | None = None,
    network: _Network | None = None,
    vrf: str | None = None,
    days: int = SEEN_WINDOW_DAYS,
    interface_vrfs: Mapping[tuple[int, str], str] | None = None,
) -> list[tuple[str, _Address]]:
    """The distinct ``(vrf, address)`` pairs seen in the last ``days`` days,
    of ``network`` only when it is given, of ``vrf`` only when it is not
    ``None`` (``_seen_filters``); an address several rows or spellings name
    is one pair. One query per table. Collectors store no VRF with an ARP
    row: with ``interface_vrfs`` (``(host_id, interface_key)`` -> VRF) such
    a row is in the VRF of the interface it was learned on."""
    filters = _seen_filters(group_ids, network, vrf, days)
    texts: dict[tuple[str, str], None] = {}
    columns = "a.vrf, a.ip_address" + ("" if interface_vrfs is None else ", a.host_id, a.interface_name")
    cursor = await db.execute(
        f"SELECT DISTINCT {columns} FROM arp_table a" + filters.arp.sql,  # nosec B608 - fixed fragments, placeholders only
        filters.arp.params,
    )
    keys: dict[str, str] = {}
    for row in rows_to_list(await cursor.fetchall()):
        row_vrf = _vrf_of(row, "vrf")
        if interface_vrfs is not None and not row_vrf:
            name = str(row.get("interface_name") or "")
            if name not in keys:
                keys[name] = interface_key(name)
            row_vrf = interface_vrfs.get((int(row["host_id"]), keys[name]), "")
        texts[(row_vrf, str(row.get("ip_address") or ""))] = None
    if filters.lease is not None:
        cursor = await db.execute(
            "SELECT DISTINCT l.address FROM dhcp_leases l" + filters.lease.sql,  # nosec B608 - fixed fragments, placeholders only
            filters.lease.params,
        )
        for row in rows_to_list(await cursor.fetchall()):
            texts[("", str(row.get("address") or ""))] = None
    if filters.client is not None:
        cursor = await db.execute(
            "SELECT DISTINCT c.ip_address, c.ip6_address FROM meraki_clients c" + filters.client.sql,  # nosec B608 - fixed fragments, placeholders only
            filters.client.params,
        )
        for row in rows_to_list(await cursor.fetchall()):
            for column in _CLIENT_ADDRESS_COLUMNS.values():
                texts[("", str(row.get(column) or ""))] = None
    if filters.cloud is not None:
        cursor = await db.execute(
            "SELECT cr.resource_type, cr.metadata_json FROM cloud_resources cr" + filters.cloud.sql,  # nosec B608 - fixed fragments, placeholders only
            filters.cloud.params,
        )
        for row in rows_to_list(await cursor.fetchall()):
            for addr in held_addresses(row.get("resource_type"), _row_metadata(row)):
                texts[("", str(addr))] = None
    pairs: dict[tuple[str, _Address], None] = {}
    for vrf, text in texts:
        addr = _parse_address(text, network)
        if addr is not None:
            pairs[(vrf, addr)] = None
    return list(pairs)


# The live leases of ``_seen_details`` with the server each is of, the newest
# lease of an address first: it names the holder.
_LEASE_DETAILS = (
    "SELECT l.address, l.mac_address, l.hostname, l.client_id, l.metadata_json, l.discovered_at,"
    " s.provider, s.name AS server_name FROM dhcp_leases l JOIN dhcp_servers s ON s.id = l.server_id"
)
_LEASE_NEWEST_FIRST = " ORDER BY l.discovered_at DESC, l.id DESC"


def _lease_holder(row: Mapping[str, Any]) -> dict[str, str]:
    """Who a lease row (with its server's ``provider`` and ``server_name``)
    names as the holder of its address: ``provider`` and ``server_name`` of
    the DHCP server, ``client_id`` (the user of a remote access lease) and
    ``source``, the kind of holder a topology collection gave the lease in
    its metadata (``remote_user``: ``netcontrol.integrations.address_use``,
    the lease feed; ``static_ip_allocation``, ``known_host``,
    ``static_host``: ``netcontrol.integrations.cato.address_use``; "" for a
    lease a DHCP server handed out)."""
    return {
        "provider": str(row.get("provider") or "").strip().lower(),
        "server_name": str(row.get("server_name") or "").strip(),
        "source": str(_row_metadata(row).get("source") or "").strip(),
        "client_id": str(row.get("client_id") or "").strip(),
    }


# The live Meraki clients of ``_seen_details``, the newest sighting of an
# address first: it names the client and gives its MAC and location.
_CLIENT_DETAILS = (
    "SELECT c.ip_address, c.ip6_address, c.mac_address, c.description, c.device_serial, c.device_name,"
    " c.port_name, c.vlan, c.ssid, c.last_seen FROM meraki_clients c"
)
_CLIENT_NEWEST_FIRST = " ORDER BY c.last_seen DESC, c.id DESC"


def _client_location(row: Mapping[str, Any]) -> dict:
    """Where a ``meraki_clients`` row saw its client, in the shape of a
    ``get_mac_endpoint_locations`` entry: ``hostname`` the Meraki device
    (``search_entry``: its name, else its serial), ``port_name`` the
    switchport, or "SSID <name>" for a wireless client (as MAC tracking
    shows it), ``vlan``, ``last_seen``; ``host_id`` ``None`` (no inventory
    host)."""
    found = _meraki_client_entry(dict(row))
    ssid = str(found["ssid"] or "").strip()
    return {
        "host_id": None,
        "hostname": str(found["hostname"] or "").strip(),
        "port_name": str(found["port_name"] or "").strip() or (f"SSID {ssid}" if ssid else ""),
        "vlan": int(found["vlan"] or 0),
        "last_seen": found["last_seen"] or None,
    }


async def get_meraki_client_location(org_ref: int, network_id: str, address: str) -> dict | None:
    """The newest live client of one Meraki network on the IPv4 or IPv6
    ``address``: ``mac_address`` and ``location`` (``_client_location``);
    ``None`` when the network lists none."""
    addr = ipaddress.ip_address(address)
    column = _CLIENT_ADDRESS_COLUMNS[addr.version]
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            _CLIENT_DETAILS  # nosec B608 - fixed fragments, placeholders only
            + f" WHERE {_CLIENT_LIVE} AND c.org_ref = ? AND c.network_id = ? AND c.{column} = ?"
            + _CLIENT_NEWEST_FIRST
            + " LIMIT 1",
            (_client_cutoff(SEEN_WINDOW_DAYS), org_ref, network_id, str(addr)),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    if not rows:
        return None
    return {
        "mac_address": str(rows[0].get("mac_address") or "").strip().lower(),
        "location": _client_location(rows[0]),
    }


# The live cloud resources of ``_seen_details`` with their account; the
# newest row that holds an address names it (``_seen_details`` compares
# their times; of rows of one time the one stored last).
_CLOUD_DETAILS = (
    "SELECT cr.provider, cr.resource_type, cr.name, cr.resource_uid, cr.metadata_json, cr.updated_at,"
    " ca.name AS account_name FROM cloud_resources cr LEFT JOIN cloud_accounts ca ON ca.id = cr.account_id"
)
_CLOUD_LATEST_FIRST = " ORDER BY cr.id DESC"


def _cloud_holder(row: Mapping[str, Any]) -> dict[str, str]:
    """Who a ``cloud_resources`` row (with its account's ``account_name``)
    names as the holder of the addresses it holds: its ``provider``
    (``aws``, ``azure``, ``gcp``), ``resource_type`` (``instance``, ``vm``,
    ``network_interface``, ``load_balancer``...), ``name`` (its resource
    UID when it has none) and ``account_name``."""
    return {
        "provider": str(row.get("provider") or "").strip().lower(),
        "resource_type": str(row.get("resource_type") or "").strip().lower(),
        "name": str(row.get("name") or row.get("resource_uid") or "").strip(),
        "account_name": str(row.get("account_name") or "").strip(),
    }


async def _seen_details(
    db, network: _Network, *, group_ids: Iterable[int] | None = None, vrf: str | None = None
) -> dict[int, dict]:
    """Every address of ``network`` seen live (of ``vrf`` when it is not
    ``None``), by its integer value: ``ip_address``, ``last_seen`` (the
    newest sighting), ``seen_via`` (``arp``, ``dhcp``, ``meraki``,
    ``cloud``), ``mac_address`` (of the newest ARP row, else of the lease,
    else of the newest Meraki client, else of the cloud interface that
    holds it), ``dhcp_hostname`` (the lease's), ``client_name`` (the
    description of the newest Meraki client), ``lease`` (who the newest
    lease names as the holder, ``_lease_holder``; ``None`` without a lease),
    ``cloud`` (the newest cloud resource that holds it, ``_cloud_holder``;
    ``None`` without one) and ``client_location`` (``_client_location`` of
    the newest Meraki client; ``None`` without one), which
    ``_with_locations`` consumes. The same address in several Meraki
    networks or organizations, cloud accounts or spellings is one entry; a
    client's IPv4 and IPv6 addresses are an entry each, with its MAC, name
    and location."""
    filters = _seen_filters(group_ids, network, vrf)
    seen: dict[int, dict] = {}
    arp_when: dict[int, str] = {}

    def entry(text: object) -> tuple[int, dict] | None:
        addr = _parse_address(text, network)
        if addr is None:
            return None
        item = seen.setdefault(
            int(addr),
            {
                "ip_address": str(addr),
                "last_seen": None,
                "seen_via": [],
                "mac_address": "",
                "dhcp_hostname": "",
                "client_name": "",
                "lease": None,
                "cloud": None,
                "client_location": None,
            },
        )
        return int(addr), item

    cursor = await db.execute(
        "SELECT a.ip_address, a.mac_address, a.last_seen FROM arp_table a" + filters.arp.sql,  # nosec B608 - fixed fragments, placeholders only
        filters.arp.params,
    )
    for row in rows_to_list(await cursor.fetchall()):
        found = entry(row.get("ip_address"))
        if found is None:
            continue
        value, item = found
        when = str(row.get("last_seen") or "")
        if "arp" not in item["seen_via"]:
            item["seen_via"].append("arp")
        if value not in arp_when or when >= arp_when[value]:
            arp_when[value] = when
            item["mac_address"] = str(row.get("mac_address") or "").strip().lower()
        item["last_seen"] = max(item["last_seen"] or "", when) or None
    if filters.lease is not None:
        cursor = await db.execute(
            _LEASE_DETAILS + filters.lease.sql + _LEASE_NEWEST_FIRST,  # nosec B608 - fixed fragments, placeholders only
            filters.lease.params,
        )
        for row in rows_to_list(await cursor.fetchall()):
            found = entry(row.get("address"))
            if found is None:
                continue
            _value, item = found
            if "dhcp" not in item["seen_via"]:
                item["seen_via"].append("dhcp")
            item["mac_address"] = item["mac_address"] or str(row.get("mac_address") or "").strip().lower()
            item["dhcp_hostname"] = item["dhcp_hostname"] or str(row.get("hostname") or "").strip()
            item["lease"] = item["lease"] or _lease_holder(row)
            item["last_seen"] = max(item["last_seen"] or "", str(row.get("discovered_at") or "")) or None
    if filters.client is not None:
        cursor = await db.execute(
            _CLIENT_DETAILS + filters.client.sql + _CLIENT_NEWEST_FIRST,  # nosec B608 - fixed fragments, placeholders only
            filters.client.params,
        )
        for row in rows_to_list(await cursor.fetchall()):
            for column in _CLIENT_ADDRESS_COLUMNS.values():
                found = entry(row.get(column))
                if found is None:
                    continue
                _value, item = found
                if "meraki" not in item["seen_via"]:
                    # The newest client row of the address (rows come newest first).
                    item["seen_via"].append("meraki")
                    item["mac_address"] = item["mac_address"] or str(row.get("mac_address") or "").strip().lower()
                    item["client_name"] = str(row.get("description") or "").strip()
                    item["client_location"] = _client_location(row)
                item["last_seen"] = max(item["last_seen"] or "", str(row.get("last_seen") or "")) or None
    if filters.cloud is not None:
        cursor = await db.execute(
            _CLOUD_DETAILS + filters.cloud.sql + _CLOUD_LATEST_FIRST,  # nosec B608 - fixed fragments, placeholders only
            filters.cloud.params,
        )
        # Per address, the time of the cloud row that names it and the MAC
        # of the interface of that row that holds it.
        cloud_when: dict[int, str] = {}
        cloud_mac: dict[int, str] = {}
        for row in rows_to_list(await cursor.fetchall()):
            when = utc_text(row.get("updated_at"))
            holder = _cloud_holder(row)
            for addr, mac in held_addresses(row.get("resource_type"), _row_metadata(row)).items():
                found = entry(str(addr))
                if found is None:
                    continue
                value, item = found
                if "cloud" not in item["seen_via"]:
                    item["seen_via"].append("cloud")
                if value not in cloud_when or when > cloud_when[value]:
                    cloud_when[value] = when
                    cloud_mac[value] = mac
                    item["cloud"] = holder
                item["last_seen"] = max(item["last_seen"] or "", when) or None
        for value, mac in cloud_mac.items():
            # The interface's MAC only when no ARP row, lease or Meraki client gave one.
            seen[value]["mac_address"] = seen[value]["mac_address"] or mac
    return seen


async def _with_locations(seen: Iterable[dict], *, group_ids: Iterable[int] | None, mac_details: bool) -> None:
    """Give each seen entry (of ``_seen_details``) its ``location``: the
    inventory switch and access port its MAC was last learned on
    (``get_mac_endpoint_locations``), else, for an address a Meraki client
    row saw, the Meraki device and port of that row (its
    ``client_location``, which is dropped here); a cloud resource gives
    none. Without ``mac_details`` (a caller without the MAC tracking
    feature) clear the MAC address and give no location."""
    entries = list(seen)
    locations = (
        await _dbcore.get_mac_endpoint_locations({e["mac_address"] for e in entries}, group_ids) if mac_details else {}
    )
    for item in entries:
        client_location = item.pop("client_location", None)
        if not mac_details:
            item["mac_address"] = ""
            item["location"] = None
            continue
        found = locations.get(item["mac_address"]) if item["mac_address"] else None
        item["location"] = found or client_location


async def get_seen_addresses(
    network: str,
    *,
    group_ids: Iterable[int] | None = None,
    vrf: str | None = None,
    mac_details: bool = False,
) -> list[dict]:
    """The addresses of ``network`` (a CIDR, or one address) seen live in the
    last ``SEEN_WINDOW_DAYS`` days (in ``vrf`` when it is not ``None``; ""
    is the global table), by address, each with ``ip_address``,
    ``last_seen``, ``seen_via``, ``dhcp_hostname``, ``client_name`` (the
    Meraki client's), ``lease`` (the holder its lease names,
    ``_lease_holder``), ``cloud`` (the cloud resource that holds it,
    ``_cloud_holder``), ``mac_address`` and ``location`` (those two only
    with ``mac_details``; ``_with_locations``). ``group_ids`` as for
    ``get_ipam_overview``. ``ValueError`` when ``network`` is no network."""
    net = ipaddress.ip_network(str(network).strip(), strict=False)
    db = await _dbcore.get_db(read_only=True)
    try:
        seen = await _seen_details(db, net, group_ids=group_ids, vrf=vrf)
    finally:
        await db.close()
    rows = [seen[value] for value in sorted(seen)]
    await _with_locations(rows, group_ids=group_ids, mac_details=mac_details)
    return rows


# Far enough back to take every sighting still stored.
_ALL_SIGHTINGS_DAYS = 36500


# The addresses one query of ``_last_seen_times`` asks for.
_SIGHTING_IN_LIMIT = 1000


def _sighting_batches(addresses: Iterable[_Address]) -> list[tuple[list[str], bool]]:
    """``addresses`` as the batches ``_last_seen_times`` asks for, each the
    IPv4 texts of one query and whether it also reads every IPv6 row (the
    first batch only, when an IPv6 address is asked for)."""
    wanted = set(addresses)
    texts = sorted(str(addr) for addr in wanted if addr.version == 4)
    batches = [texts[i : i + _SIGHTING_IN_LIMIT] for i in range(0, len(texts), _SIGHTING_IN_LIMIT)] or [[]]
    any_v6 = any(addr.version == 6 for addr in wanted)
    return [(batch, any_v6 and index == 0) for index, batch in enumerate(batches) if batch or (any_v6 and index == 0)]


def _sighting_condition(columns: Mapping[int, str], texts: list[str], any_v6: bool) -> tuple[str, tuple]:
    """An SQL condition (with its parameters) that keeps the rows whose
    IPv4 column (``columns[4]``) is one of ``texts`` and, with ``any_v6``,
    those whose IPv6 column holds IPv6 text (``_address_pattern``: its
    spelling is not fixed, so the caller picks the addresses)."""
    parts: list[str] = []
    if texts:
        parts.append(f"{columns[4]} IN ({','.join('?' * len(texts))})")
    if any_v6:
        parts.append(f"{columns[6]} LIKE '%:%'")
    return " AND (" + " OR ".join(parts) + ")", tuple(texts)


async def _last_seen_times(
    db,
    group_ids: Iterable[int] | None,
    interface_vrfs: Mapping[tuple[int, str], str],
    addresses: Iterable[_Address],
) -> dict[_Address, list[tuple[str, str]]]:
    """Per address of ``addresses``, ``(vrf, when)`` of its sightings still
    stored, however old (``_seen_filters``; ``group_ids`` as there), ``when``
    as ``utc_text``; ``interface_vrfs`` as for ``_seen_addresses``.

    Only the rows of those addresses are read: an IPv4 address by its text
    (``_SIGHTING_IN_LIMIT`` a query), IPv6 rows all at once when one is asked
    for. The cloud resources, which hold their addresses in JSON, are read
    whole (current rows only: ``SEEN_CURRENT_ONLY``)."""
    wanted = set(addresses)
    found: dict[_Address, list[tuple[str, str]]] = {}
    if not wanted:
        return found
    filters = _seen_filters(group_ids, None, days=_ALL_SIGHTINGS_DAYS)

    def add(vrf: str, text: object, when: object) -> None:
        addr = _parse_address(text)
        stamp = utc_text(when)
        if addr in wanted and stamp:
            found.setdefault(addr, []).append((vrf, stamp))

    for texts, any_v6 in _sighting_batches(wanted):
        only, only_params = _sighting_condition({4: "a.ip_address", 6: "a.ip_address"}, texts, any_v6)
        cursor = await db.execute(
            "SELECT a.vrf, a.ip_address, a.host_id, a.interface_name, MAX(a.last_seen) AS seen FROM arp_table a"
            + filters.arp.sql  # nosec B608 - fixed fragments, placeholders only
            + only
            + " GROUP BY a.vrf, a.ip_address, a.host_id, a.interface_name",
            (*filters.arp.params, *only_params),
        )
        for row in rows_to_list(await cursor.fetchall()):
            learned_on = (int(row["host_id"]), interface_key(str(row.get("interface_name") or "")))
            add(_vrf_of(row, "vrf") or interface_vrfs.get(learned_on, ""), row.get("ip_address"), row.get("seen"))
        if filters.lease is not None:
            only, only_params = _sighting_condition({4: "l.address", 6: "l.address"}, texts, any_v6)
            cursor = await db.execute(
                "SELECT l.address, l.discovered_at FROM dhcp_leases l" + filters.lease.sql + only,  # nosec B608 - fixed fragments, placeholders only
                (*filters.lease.params, *only_params),
            )
            for row in rows_to_list(await cursor.fetchall()):
                add("", row.get("address"), row.get("discovered_at"))
        if filters.client is not None:
            client_columns = {version: f"c.{column}" for version, column in _CLIENT_ADDRESS_COLUMNS.items()}
            only, only_params = _sighting_condition(client_columns, texts, any_v6)
            cursor = await db.execute(
                "SELECT c.ip_address, c.ip6_address, c.last_seen FROM meraki_clients c" + filters.client.sql + only,  # nosec B608 - fixed fragments, placeholders only
                (*filters.client.params, *only_params),
            )
            for row in rows_to_list(await cursor.fetchall()):
                for column in _CLIENT_ADDRESS_COLUMNS.values():
                    add("", row.get(column), row.get("last_seen"))
    if filters.cloud is not None:
        cursor = await db.execute(
            "SELECT cr.resource_type, cr.metadata_json, cr.updated_at FROM cloud_resources cr" + filters.cloud.sql,  # nosec B608 - fixed fragments, placeholders only
            filters.cloud.params,
        )
        for row in rows_to_list(await cursor.fetchall()):
            for addr in held_addresses(row.get("resource_type"), _row_metadata(row)):
                add("", addr, row.get("updated_at"))
    return found


class _SeenIndex:
    """Addresses (seen live, or of inventory hosts) as sorted integers per
    (VRF, IP version), to list those of an address range quickly (the
    utilization snapshots)."""

    def __init__(self, pairs: Iterable[tuple[str, _Address]]) -> None:
        by_key: dict[tuple[str, int], set[int]] = {}
        for vrf, addr in pairs:
            by_key.setdefault((vrf, addr.version), set()).add(int(addr))
        self._sorted = {key: sorted(values) for key, values in by_key.items()}

    def within(self, version: int, first: int, last: int, vrf: str | None = None) -> list[int]:
        """The addresses from ``first`` to ``last`` (of ``vrf``; ``None``: any VRF)."""
        found: list[int] = []
        for (key_vrf, key_version), values in self._sorted.items():
            if key_version == version and (vrf is None or key_vrf == vrf):
                found.extend(values[bisect_left(values, first) : bisect_right(values, last)])
        return found


# Cloud resources that own an address range (a VPC, a VNet), as opposed to
# the subnets carved out of one. Only these take part in overlap detection,
# so a VPC and its own subnets are not reported against each other.
_CLOUD_CONTAINER_TYPES = ("vpc", "vnet")
# The only cloud resources whose range is a subnet of the address space: a
# network and the subnets carved out of it. Any other resource with a range
# (a route's destination, a rule of a security group or a network ACL) only
# refers to addresses and is never listed.
_CLOUD_SUBNET_TYPES = (*_CLOUD_CONTAINER_TYPES, "subnet")
# Per provider, the metadata key of a cloud subnet that names its network and
# the resource UID prefix of that network. The overlap check tells a range in
# a subnet of these networks from one in their unused address space.
_CLOUD_NETWORK_OF_SUBNET = {
    "aws": ("vpc_id", "aws:vpc:"),
    "azure": ("vnet_id", "azure:vnet:"),
    "gcp": ("network_id", "gcp:vpc:"),
}
# Providers whose networks have no range of their own: the ranges of a
# network are those of its subnets, so each subnet range is held by its
# network in the overlap check. A GCP legacy network (a range, no subnets)
# is compared as it is, like a VPC without subnets before it.
_CLOUD_SUBNETS_HOLD_RANGES = ("gcp",)
# The metadata keys of a cloud network or subnet that hold its ranges beside
# its ``cidr`` (``_cloud_ranges``): a list of ranges, a list of
# ``{"name", "cidr"}`` or one range.
_CLOUD_RANGE_KEYS = (
    "address_prefixes",
    "cidr_blocks",
    "ipv6_cidr_blocks",
    "ipv6_cidrs",
    "secondary_ranges",
    "ipv6_cidr",
)
# Checked kinds that are no LAN of the site: a VPN address pool and the range a
# VLAN is advertised into the VPN as. Whether a site sits in a cloud network
# is decided by its LAN ranges alone.
_NOT_LAN_KINDS = ("pool", "vpn_nat")
_VLAN_IN_NAME = re.compile(r"\bVLAN (\d+)\b")
_PREVIEW = 3
# The nested pairs the overview lists (the range groups are not capped).
OVERLAP_LIMIT = 500
# The owners a range group lists; ``owners_truncated`` counts the rest.
RANGE_GROUP_OWNER_LIMIT = 200
# The owners of a range group, the ones that make it a finding first.
_OWNER_ORDER = {
    ipam_reach.REACH_ROUTED: 0,
    ipam_reach.REACH_UNKNOWN: 1,
    ipam_reach.REACH_NAT: 2,
    ipam_reach.REACH_LOCAL: 3,
}


def _known_in_vpn(current: bool | None, other: Any) -> bool | None:
    """The VPN participation of a range one owner lists twice (a VLAN and
    its switch SVI): a known value wins over none, advertised over not."""
    if other is None:
        return current
    return bool(other) if current is None else current or bool(other)


def _network_of(raw: Any) -> _Network | None:
    try:
        return ipaddress.ip_network(str(raw or "").strip(), strict=False)
    except ValueError:
        return None


def _canonical_network(raw: Any) -> str:
    net = _network_of(raw)
    return str(net) if net is not None else ""


def _inside(inner: _Network, outer: _Network) -> bool:
    """``inner`` lies inside ``outer`` (or is it); never across IP versions."""
    return inner.version == outer.version and inner.subnet_of(outer)


def _row_metadata(row: Mapping[str, Any]) -> dict[str, Any]:
    """The ``metadata_json`` of a row (a cloud resource, a DHCP lease) as a dict (``{}`` when unreadable)."""
    raw = row.get("metadata_json")
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(str(raw or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _cloud_ranges(cidr: str, metadata: Mapping[str, Any]) -> list[str]:
    """The ranges of a cloud network or subnet, each once, its ``cidr``
    first, then the others its metadata lists: ``address_prefixes`` of an
    Azure VNet or subnet (IPv4 and IPv6), ``cidr_blocks`` and
    ``ipv6_cidr_blocks`` of an AWS VPC, ``ipv6_cidrs`` of an AWS subnet,
    the ``cidr`` of each of the ``secondary_ranges`` of a GCP subnet and its
    ``ipv6_cidr``. The subnet list, the known subnets and the overlap check
    all read these, so a range is listed where it is checked."""
    candidates: list[Any] = [cidr]
    for key in _CLOUD_RANGE_KEYS:
        listed = metadata.get(key)
        if isinstance(listed, list):
            candidates.extend(item.get("cidr") if isinstance(item, dict) else item for item in listed)
        elif isinstance(listed, str):
            candidates.append(listed)
    found: dict[str, None] = {}
    for raw in candidates:
        net = _network_of(raw)
        if net is not None and net.prefixlen > 0:
            found[str(net)] = None
    return list(found)


def _cloud_held_ranges(
    ranges: Iterable[str], owner: str, name: str, account: str, provider: str, resource_type: str
) -> list[dict[str, Any]]:
    """The overlap check entries (``find_subnet_overlaps``) of the ranges a
    cloud network holds: ``owner`` its owner key, ``name`` its name,
    ``account`` the name of its cloud account, ``resource_type`` what it is
    (``vpc``, ``vnet``)."""
    return [
        {
            "cidr": cidr,
            "owner": owner,
            "label": f"{name} ({account})" if account else name,
            "source": "cloud",
            "provider": provider,
            "name": resource_type,
            "in_vpn": None,
        }
        for cidr in ranges
    ]


def _cloud_network_uid(provider: str, metadata: Mapping[str, Any]) -> str:
    """The resource UID of the network a cloud subnet belongs to, as the
    collectors build it (``aws:vpc:<vpc_id>``, ``azure:vnet:<vnet_id>``,
    ``gcp:vpc:<network_id>``); ``""`` when it names none or its provider is not in
    ``_CLOUD_NETWORK_OF_SUBNET``."""
    key, prefix = _CLOUD_NETWORK_OF_SUBNET.get(provider, ("", ""))
    network_id = str(metadata.get(key) or "") if key else ""
    return f"{prefix}{network_id}" if network_id else ""


def _cloud_network_owner(row: Mapping[str, Any]) -> tuple[str, str] | None:
    """The owner key and name of the cloud network whose ranges a
    ``cloud_resources`` row gives: the network itself (a VPC, a VNet), or,
    for a subnet of a provider whose networks have no range of their own
    (GCP), the subnet's network. ``None`` for any other row."""
    resource_type = str(row.get("resource_type") or "").lower()
    provider = str(row.get("provider") or "")
    if resource_type in _CLOUD_CONTAINER_TYPES:
        name = str(row.get("name") or row.get("resource_uid") or "").strip()
        return ipam_reach.cloud_owner_key(provider, str(row.get("resource_uid") or name)), name
    if resource_type != "subnet" or provider not in _CLOUD_SUBNETS_HOLD_RANGES:
        return None
    metadata = _row_metadata(row)
    network_uid = _cloud_network_uid(provider, metadata)
    if not network_uid:
        return None
    name = str(metadata.get("network_name") or network_uid.rsplit(":", 1)[-1])
    return ipam_reach.cloud_owner_key(provider, network_uid), name


async def list_ipam_cloud_networks() -> list[dict[str, str]]:
    """The cloud networks (VPCs, VNets) the overlap check of the overview
    holds ranges for, each once: ``owner_key``, ``name``, ``provider`` and
    ``account_name``. What a reach rule may name."""
    db = await _dbcore.get_db()
    try:
        rows = await _cloud_subnet_resources(db)
    finally:
        await db.close()
    networks: dict[str, dict[str, str]] = {}
    for row in rows:
        owner = _cloud_network_owner(row)
        cidr = str(row.get("cidr") or "").strip()
        if owner is None or _network_of(cidr) is None or not _cloud_ranges(cidr, _row_metadata(row)):
            continue
        key, name = owner
        networks.setdefault(
            key,
            {
                "owner_key": key,
                "name": name,
                "provider": str(row.get("provider") or ""),
                "account_name": str(row.get("account_name") or ""),
            },
        )
    return list(networks.values())


class _CloudNetworks:
    """The cloud networks (VPCs, VNets) of the overlap check by owner key,
    each with its ranges and its subnets, and the ranges every owner holds
    (``held``; ``lans``: its LAN ranges), to tell a range in one of a
    network's subnets from one in its unused address space and from a site
    that sits in the network."""

    def __init__(
        self,
        networks: Mapping[str, Mapping[str, Any]],
        lans: Mapping[str, list[_Network]],
        held: Mapping[str, list[_Network]],
    ) -> None:
        self._ranges: dict[str, PrefixIndex[_Network]] = {}
        self._subnets: dict[str, list[tuple[_Network, dict[str, str]]]] = {}
        self._holding: dict[str, PrefixIndex[dict[str, str]]] = {}
        for key, network in networks.items():
            ranges = [net for net in map(_network_of, network.get("ranges") or ()) if net is not None]
            subnets: list[tuple[_Network, dict[str, str]]] = []
            for item in network.get("subnets") or ():
                net = _network_of(item.get("subnet"))
                if net is not None:
                    subnets.append((net, {"subnet": str(net), "name": str(item.get("name") or "")}))
            subnets.sort(key=lambda s: (s[0].version, int(s[0].network_address), s[0].prefixlen))
            self._ranges[key] = PrefixIndex((net, net) for net in ranges)
            self._subnets[key] = subnets
            self._holding[key] = PrefixIndex(subnets)
        self._lans = lans
        self._held = held
        self._sits: dict[tuple[str, str], bool] = {}
        self._sites_in: dict[str, list[_Network]] = {}

    def __contains__(self, owner_key: object) -> bool:
        return owner_key in self._ranges

    def sits_in(self, owner_key: str, network: str) -> bool:
        """Every LAN range ``owner_key`` holds lies inside a range of
        ``network``, and it holds at least one."""
        key = (owner_key, network)
        if key not in self._sits:
            lans = self._lans.get(owner_key) or []
            ranges = self._ranges[network]
            self._sits[key] = bool(lans) and all(ranges.match(lan) is not None for lan in lans)
        return self._sits[key]

    def subnet_at(self, network: str, net: _Network) -> dict[str, str] | None:
        """The subnet of ``network`` (``subnet``, ``name``) that holds
        ``net``, the most specific; else the first inside it; ``None`` when
        none of its subnets uses these addresses."""
        holder = self._holding[network].match(net)
        if holder is not None:
            return holder
        return next((item for sub, item in self._subnets[network] if _inside(sub, net)), None)

    def covered(self, network: str, net: _Network) -> bool:
        """A site that sits in ``network`` holds a range that overlaps
        ``net``: it stands for the network there, so the range is compared
        with that site's, not with the network's address space."""
        if network not in self._sites_in:
            self._sites_in[network] = [
                held
                for owner, ranges in self._held.items()
                if owner not in self._ranges and self.sits_in(owner, network)
                for held in ranges
            ]
        return any(_inside(held, net) or _inside(net, held) for held in self._sites_in[network])


def _settle_cloud_group(
    held: list[dict[str, Any]],
    net: _Network,
    cloud: _CloudNetworks,
    record: Callable[[str, dict[str, Any], dict[str, Any], dict[str, str] | None], None],
) -> tuple[list[dict[str, Any]], dict[str, str] | None]:
    """The holders of one exact range (``net``, in group order) that make a
    finding with each other, and the cloud subnet whose addresses the range
    uses (``None``: none).

    A cloud network (VPC, VNet) among them is left out when a site that sits
    in it holds the range too (the site stands for it; a site stands for one
    network only, so two networks holding the range still conflict), or,
    when it is the only network: when a site that sits in it holds a range
    that overlaps this one elsewhere (``_CloudNetworks.covered``), or when
    none of its subnets uses the range (address space only). Each site that
    sits in a network left out is recorded as ``cloud_network``, each site
    beside a network that holds the range as address space only as
    ``cloud_space``."""
    containers = [side for side in held if side["owner_key"] in cloud]
    if not containers:
        return held, None
    sites = [side for side in held if side["owner_key"] not in cloud]
    dropped: set[str] = set()
    standing_in: set[str] = set()
    cloud_subnet: dict[str, str] | None = None
    for network in containers:
        key = network["owner_key"]
        used = cloud.subnet_at(key, net)
        inside = [site for site in sites if cloud.sits_in(site["owner_key"], key)]
        stand_in = next((site for site in inside if site["owner_key"] not in standing_in), None)
        if stand_in is not None:
            standing_in.add(stand_in["owner_key"])
            dropped.add(key)
            for site in inside:
                record(ipam_reach.CLOUD_RANGE_NETWORK, site, network, used)
        elif len(containers) > 1:
            # Another network holds the range too: a finding between them.
            continue
        elif cloud.covered(key, net):
            dropped.add(key)
        elif used is not None:
            cloud_subnet = used
        else:
            for site in sites:
                record(ipam_reach.CLOUD_RANGE_SPACE, site, network, None)
            dropped.add(key)
    return [side for side in held if side["owner_key"] not in dropped], cloud_subnet


def find_subnet_overlaps(
    entries: list[dict],
    limit: int = OVERLAP_LIMIT,
    reach_rules: Iterable[Mapping[str, Any]] = (),
    cloud_networks: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The ranges owners hold that overlap another owner's range, classified
    by the reach of each side (``netcontrol.ipam_reach``).

    Each entry is ``{"cidr", "owner", "label", "source", "provider", "name",
    "in_vpn", "nat_subnet", "kind"}``; ``owner`` is the owner key (a site of a
    Topology collection, a VPC), so the same range listed twice by one owner
    (its VLAN and the switch SVI) is one side, ``nat_subnet`` the range a
    VLAN is advertised into the VPN as, ``kind`` the topology kind of the
    range (a ``pool`` or ``vpn_nat`` range is no LAN of its site). A side's
    reach is what the platform reports, else what a rule of ``reach_rules``
    sets (``ipam_reach.resolve_reach``).

    ``cloud_networks`` names the cloud networks (VPCs, VNets) among the
    owners: owner key -> ``{"ranges": [cidr, ...], "subnets": [{"subnet",
    "name"}, ...]}``, its ranges (``entries`` lists each of them too) and the
    subnets carved out of them. A site's range inside a network's range, or
    the same range, is then a finding only when the site does not sit in the
    network (some LAN range it holds lies outside the network's ranges, or
    it holds none) and the range overlaps a subnet of the network: the pair
    or group carries that ``cloud_subnet`` (``subnet``, ``name``: the one
    that holds the range, else the first inside it). The others are listed
    in ``cloud_ranges``, except a range that overlaps a range of a site
    that sits in the network: that site stands for the network, so the two
    sites' ranges are compared instead. A site never stands for another
    site, and two networks, or a site's range that holds a network's,
    compare as before.

    Returns:

    - ``range_groups``: each exact range two or more owners hold, once
      (``subnet``, ``kind``, ``owner_count``, ``reach_counts``, the first
      ``RANGE_GROUP_OWNER_LIMIT`` ``owners``, routed first,
      ``owners_truncated`` and ``cloud_subnet``), VPN conflicts first, then
      shadowed, overlap, shared local, then by address. A network a site
      that holds the range sits in is no holder (the site stands for it).
    - ``overlaps``: ranges inside another owner's range (``relation``
      "contains", ``a`` holds ``b``) that are a finding (two local sides are
      not), each with its ``kind``, ``vpn_conflict`` and ``cloud_subnet``;
      the first ``limit``, VPN conflicts, then shadowed, then overlaps, by
      address.
    - ``cloud_ranges``: each site range in a cloud network that is not a
      finding (``kind`` ``ipam_reach.CLOUD_RANGE_NETWORK`` when the site sits
      in the network, ``CLOUD_RANGE_SPACE`` when none of its subnets uses
      the range; ``site`` and ``network`` sides, ``cloud_subnet`` or
      ``None``), by address.
    - The counts: ``overlap_count`` (findings: the groups that are not
      shared local and every nested pair, before the limit),
      ``vpn_overlap_count``, ``shadowed_overlap_count``,
      ``shared_local_count`` (shared local groups) and ``cloud_range_count``
      (not findings).
    - Per range: ``subnet_reach_counts`` (the reach of its distinct owners)
      and ``subnet_overlap_counts`` (the findings listed that it is part of,
      a group once).
    """
    rules = list(reach_rules)
    owned: dict[tuple[str, str], dict[str, Any]] = {}
    networks: dict[str, _Network] = {}
    # The ranges of each owner, and its LAN ranges, for whether a site sits
    # in a cloud network.
    held_ranges: dict[str, list[_Network]] = {}
    lans: dict[str, list[_Network]] = {}
    for entry in entries:
        net = _network_of(entry.get("cidr"))
        if net is None or net.prefixlen == 0:
            continue
        key = (str(net), str(entry.get("owner") or ""))
        held_ranges.setdefault(key[1], []).append(net)
        if str(entry.get("kind") or "") not in _NOT_LAN_KINDS:
            lans.setdefault(key[1], []).append(net)
        nat_subnet = _canonical_network(entry.get("nat_subnet"))
        found = owned.get(key)
        if found is not None:
            found["in_vpn"] = _known_in_vpn(found["in_vpn"], entry.get("in_vpn"))
            found["nat_subnet"] = found["nat_subnet"] or nat_subnet
            continue
        networks[key[0]] = net
        owned[key] = {
            "subnet": key[0],
            "owner": str(entry.get("label") or entry.get("owner") or ""),
            "source": str(entry.get("source") or ""),
            "provider": str(entry.get("provider") or ""),
            "name": str(entry.get("name") or ""),
            "in_vpn": _known_in_vpn(None, entry.get("in_vpn")),
            "owner_key": key[1],
            "nat_subnet": nat_subnet,
        }
    cloud = _CloudNetworks(cloud_networks or {}, lans, held_ranges)

    by_subnet: dict[str, list[dict[str, Any]]] = {}
    for side in owned.values():
        reach = ipam_reach.resolve_reach(side["subnet"], side["owner_key"], side["in_vpn"], side["nat_subnet"], rules)
        side.update(
            reach=reach["reach"],
            reach_source=reach["reach_source"],
            nat_subnet=reach["nat_subnet"],
            rule_disagrees=reach["rule_disagrees"],
        )
        by_subnet.setdefault(side["subnet"], []).append(side)

    def address(subnet: str) -> tuple[int, int, int]:
        net = networks[subnet]
        return (net.version, int(net.network_address), net.prefixlen)

    # Site ranges in a cloud network that are not findings.
    cloud_ranges: list[dict[str, Any]] = []

    def record(kind: str, site: dict[str, Any], network: dict[str, Any], cloud_subnet: dict[str, str] | None) -> None:
        cloud_ranges.append({"kind": kind, "site": site, "network": network, "cloud_subnet": cloud_subnet})

    # The same range held by several owners: one group, not a pair per two owners.
    groups: list[dict[str, Any]] = []
    for subnet, held in by_subnet.items():
        if len(held) < 2:
            continue
        ordered = sorted(held, key=lambda s: (_OWNER_ORDER.get(s["reach"], 9), s["owner"].lower(), s["owner_key"]))
        ordered, group_subnet = _settle_cloud_group(ordered, networks[subnet], cloud, record)
        if len(ordered) < 2:
            continue
        reaches = [side["reach"] for side in ordered]
        groups.append(
            {
                "subnet": subnet,
                "kind": ipam_reach.group_kind(reaches),
                "owner_count": len(ordered),
                "reach_counts": ipam_reach.reach_counts(reaches),
                "owners": ordered[:RANGE_GROUP_OWNER_LIMIT],
                "owners_truncated": max(0, len(ordered) - RANGE_GROUP_OWNER_LIMIT),
                "cloud_subnet": group_subnet,
            }
        )
    groups.sort(key=lambda g: (ipam_reach.overlap_rank(g["kind"]), address(g["subnet"])))

    # A range inside another owner's range. Sorted by start address then by
    # size (largest first), a range overlaps exactly the earlier ranges whose
    # end has not been passed; CIDR blocks never partially overlap, so an
    # earlier range of another length holds the current one.
    nets = sorted(
        (
            (net.version, int(net.network_address), net.prefixlen, int(net.broadcast_address), side)
            for side in owned.values()
            for net in (networks[side["subnet"]],)
        ),
        key=lambda t: t[:3],
    )
    active: list[tuple[int, int, int, int, dict[str, Any]]] = []
    pairs: list[dict[str, Any]] = []
    # (network, range, site) of each site range already set against a cloud network.
    in_cloud: set[tuple[str, str, str]] = set()
    for current in nets:
        version, start, prefixlen, _end, side = current
        active = [a for a in active if a[0] == version and a[3] >= start]
        for _version, _start, other_len, _other_end, other in active:
            if other_len == prefixlen or other["owner_key"] == side["owner_key"]:
                continue
            cloud_subnet: dict[str, str] | None = None
            if other["owner_key"] in cloud and side["owner_key"] not in cloud:
                # A site's range inside a cloud network's address space.
                mark = (other["owner_key"], side["subnet"], side["owner_key"])
                if mark in in_cloud:
                    continue
                in_cloud.add(mark)
                cloud_subnet = cloud.subnet_at(other["owner_key"], networks[side["subnet"]])
                if cloud.sits_in(side["owner_key"], other["owner_key"]):
                    record(ipam_reach.CLOUD_RANGE_NETWORK, side, other, cloud_subnet)
                    continue
                if cloud.covered(other["owner_key"], networks[side["subnet"]]):
                    # Compared with the range of a site in the network instead.
                    continue
                if cloud_subnet is None:
                    record(ipam_reach.CLOUD_RANGE_SPACE, side, other, None)
                    continue
            kind = ipam_reach.pair_kind(other["reach"], side["reach"])
            if kind is None:
                continue
            pairs.append(
                {
                    "relation": "contains",
                    "kind": kind,
                    "vpn_conflict": kind == ipam_reach.OVERLAP_VPN_CONFLICT,
                    "a": other,
                    "b": side,
                    "cloud_subnet": cloud_subnet,
                }
            )
        active.append(current)
    # Stable: by kind, each kind by address. The limit never drops a more
    # serious pair while a lesser one is listed.
    pairs.sort(key=lambda pair: ipam_reach.overlap_rank(pair["kind"]))
    listed = pairs[:limit]
    cloud_ranges.sort(
        key=lambda item: (
            address(item["site"]["subnet"]),
            item["site"]["owner"].lower(),
            item["network"]["owner"].lower(),
            address(item["network"]["subnet"]),
        )
    )

    findings = [g for g in groups if g["kind"] != ipam_reach.OVERLAP_SHARED_LOCAL]
    subnet_overlap_counts: dict[str, int] = {}
    for group in findings:
        subnet_overlap_counts[group["subnet"]] = subnet_overlap_counts.get(group["subnet"], 0) + 1
    for pair in listed:
        for sn in (pair["a"]["subnet"], pair["b"]["subnet"]):
            subnet_overlap_counts[sn] = subnet_overlap_counts.get(sn, 0) + 1

    def tally(kind: str) -> int:
        return sum(1 for g in groups if g["kind"] == kind) + sum(1 for p in pairs if p["kind"] == kind)

    return {
        "range_groups": groups,
        "overlaps": listed,
        "cloud_ranges": cloud_ranges,
        "overlap_count": len(findings) + len(pairs),
        "vpn_overlap_count": tally(ipam_reach.OVERLAP_VPN_CONFLICT),
        "shadowed_overlap_count": tally(ipam_reach.OVERLAP_SHADOWED),
        "shared_local_count": len(groups) - len(findings),
        "cloud_range_count": len(cloud_ranges),
        "subnet_reach_counts": {
            subnet: ipam_reach.reach_counts(side["reach"] for side in held) for subnet, held in by_subnet.items()
        },
        "subnet_overlap_counts": subnet_overlap_counts,
    }


async def get_ipam_overview(
    group_id: int | None = None,
    include_cloud: bool = True,
    include_external: bool = True,
    topology_subnets: list[dict] | None = None,
    *,
    group_ids: Iterable[int] | None = None,
    prefix_scope: tuple[str, tuple] | None = None,
    allocation_scope: tuple[str, tuple] | None = None,
    preview: int | None = _PREVIEW,
    include_inferred: bool = True,
    seen: bool = True,
    reach_rules: Iterable[Mapping[str, Any]] | None = None,
) -> dict:
    """Return a merged IPAM overview across inventory, cloud, external and
    topology sources.

    On-prem subnets are the networks inventory devices have an interface
    address in (an SVI, a routed port: ``interface_addresses``, read from
    their stored configurations; never a /32 or /128) and the network of a
    host address stored with its prefix. An inventory host is counted in the
    most specific subnet of any source that holds its address (in its VRF;
    cloud and topology subnets have none), which makes it an address in
    use there, not a holder of the subnet. Only a host that no subnet holds
    is given a guessed one (/24, /64): such a subnet is ``inferred`` and is
    listed with ``include_inferred`` only; ``summary.unplaced_host_count``
    counts those hosts either way.

    ``preview``: how many gateway, cloud resource and topology site names
    each subnet lists (``None``: every one, for an export).

    Object scope (``netcontrol.object_scope``; ``None``: no filter):
    ``group_ids`` keeps the hosts of those inventory groups,
    ``prefix_scope`` / ``allocation_scope`` are SQL conditions on the
    prefixes (alias ``p``) and allocations (alias ``a``) kept.

    ``topology_subnets`` are the rows of the topology subnet index (Meraki
    VLANs, single LANs and SVIs, the ranges Meraki VLANs are advertised into
    the VPN as (``vpn_nat``), Cato and Appgate network ranges, the
    connected subnets of FMC, Panorama and OPNsense firewalls and VPN address
    pools), each with
    ``org_ref``, ``org_name`` and ``provider``; ``None`` leaves topology out.
    They have no VRF and are keyed with vrf="", like cloud resources.

    Overlaps (``find_subnet_overlaps``): the cloud networks (VPCs, VNets;
    every range of one: an Azure VNet's address prefixes, an AWS VPC's CIDR
    blocks) and the topology ranges sites own, each with its reach (routed,
    local, VPN NAT, unknown: ``netcontrol.ipam_reach``); ``reach_rules``
    (rule dicts as ``ipam_reach`` documents them) set the reach where the
    platform reports none. ``range_groups`` lists each range several owners
    hold once, ``overlaps`` the ranges inside another owner's range that are
    a finding. A site range in a cloud network is a finding only when it
    uses the addresses of a subnet of the network (an AWS subnet's
    ``vpc_id``, an Azure subnet's ``vnet_id``) and the site does not sit in
    the network; ``cloud_ranges`` lists the others (``summary.cloud_range_count``).
    A subnet row without a VRF has ``reach_counts`` (its owners by reach)
    and ``overlap_count`` (the findings it is part of).

    Of the cloud resources only networks (a VPC, a VNet) and their subnets
    are listed; each subnet names the ``cloud_providers``,
    ``topology_providers`` and ``external_providers`` (IPAM source
    providers) that hold it.

    Capacity: ``allocated_address_count`` (and ``used_count``) counts the
    distinct inventory host addresses in the subnet, as it always has.
    ``seen_address_count`` counts the addresses seen live there (see
    ``SEEN_WINDOW_DAYS``; matched to subnets like inventory hosts),
    ``unrecorded_address_count`` those of them that no inventory host,
    device interface or IPAM allocation has and no reserved range holds.
    ``in_use_address_count`` is the union of the host, allocation, device
    interface (of every device, in scope or not) and seen addresses;
    ``utilization_pct`` is its share of the usable addresses and
    ``available_address_count`` the usable addresses neither in use nor
    reserved, each address counted once. ``seen=False`` reads no seen
    address (a caller that wants the subnet list only); the addresses cloud
    resources hold are seen whatever ``include_cloud`` says (it lists the
    cloud networks and subnets, as ``topology_subnets`` does the topology
    ones). An IPAM allocation
    counts in the subnet (``prefix_subnet``) and VRF its row names, of any
    source, and ``external_allocation_count`` counts those rows; every
    count of a row is what ``get_ipam_subnet_detail`` of the same subnet
    and VRF counts (a host or seen address of a more specific subnet
    aside, which the overview counts there only).
    """
    db = await _dbcore.get_db(read_only=True)
    try:
        # ── 1. Inventory hosts ──────────────────────────────────────────────
        scope_sql, scope_params = _group_ids_condition("h.group_id", group_ids)
        scope_and = f" AND {scope_sql}" if scope_sql else ""
        cursor = await db.execute(
            """SELECT h.ip_address, h.vrf_name, h.vlan_id, h.group_id, g.name AS group_name
               FROM hosts h
               JOIN inventory_groups g ON h.group_id = g.id
               WHERE h.ip_address != '' AND h.ip_address IS NOT NULL"""
            + scope_and,  # nosec B608 - placeholders only
            scope_params,
        )
        scoped_host_rows = rows_to_list(await cursor.fetchall())
        # With an inventory group chosen its hosts are the ones counted; the
        # other hosts of the caller's scope still make a seen address recorded.
        host_rows = (
            scoped_host_rows
            if group_id is None
            else [row for row in scoped_host_rows if row.get("group_id") == group_id]
        )
        # (vrf, address) of every host, allocation and device interface the
        # caller sees: a seen address among them is not unrecorded.
        recorded: set[tuple[str, int]] = set()
        interface_texts: set[tuple[str, str]] = set()

        # Subnets are scoped by (subnet, vrf) so the same RFC1918 range in
        # different VRFs does not collapse into one row. Empty VRF = "global".
        subnet_hosts: dict[tuple[str, str], list[dict]] = {}
        subnet_vlans: dict[tuple[str, str], set[str]] = {}
        # Conflict key is (vrf, ip): same IP in different inventory groups but
        # the same VRF is a real conflict; different VRFs are not.
        ip_groups: dict[tuple[str, str], set[str]] = {}
        # Hosts per (vrf, ip), counted here so the duplicate list does not
        # rescan every host for each duplicate address.
        ip_host_count: dict[tuple[str, str], int] = {}

        # ── 1b. The subnets inventory devices are a gateway of ──────────────
        # The network of every address a stored configuration puts on an
        # interface (an SVI, a routed port). A host address (a loopback) is
        # no subnet.
        cursor = await db.execute(
            """SELECT a.network, a.address, a.vrf_name, a.interface, a.svi_vid, h.hostname, h.group_id,
                      g.name AS group_name
               FROM interface_addresses a
               JOIN hosts h ON h.id = a.host_id
               JOIN inventory_groups g ON h.group_id = g.id
               WHERE a.network != ''"""
            + scope_and
            + " ORDER BY lower(h.hostname), a.interface, a.id",  # nosec B608 - placeholders only
            scope_params,
        )
        interface_keys: set[tuple[str, str]] = set()
        gateway_names: dict[tuple[str, str], dict[str, None]] = {}
        gateway_groups: dict[tuple[str, str], set[str]] = {}
        # Many interfaces share a network: each text is parsed once (None:
        # not a network, or one address).
        network_texts: dict[str, str | None] = {}
        for row in rows_to_list(await cursor.fetchall()):
            iface_vrf = _vrf_of(row)
            interface_texts.add((iface_vrf, str(row.get("address") or "").strip()))
            if group_id is not None and row.get("group_id") != group_id:
                continue
            text = str(row.get("network") or "").strip()
            if text not in network_texts:
                try:
                    net = ipaddress.ip_network(text, strict=False)
                    network_texts[text] = str(net) if net.prefixlen < net.max_prefixlen else None
                except ValueError:
                    network_texts[text] = None
            subnet_text = network_texts[text]
            if subnet_text is None:
                continue
            k = (subnet_text, iface_vrf)
            interface_keys.add(k)
            gateway_names.setdefault(k, {})[f"{row['hostname']} ({row['interface']})"] = None
            gateway_groups.setdefault(k, set()).add(row["group_name"])
            if int(row.get("svi_vid") or 0):
                subnet_vlans.setdefault(k, set()).add(str(row["svi_vid"]))

        # ── 2. Cloud resources (no VRF concept - keyed with vrf="") ─────────
        cloud_keys: set[tuple[str, str]] = set()
        subnet_cloud_count: dict[tuple[str, str], int] = {}
        cloud_names: dict[tuple[str, str], list[str]] = {}
        cloud_providers: dict[tuple[str, str], set[str]] = {}
        # Ranges checked for overlaps: cloud containers and owned topology subnets.
        owned_ranges: list[dict] = []
        # Each cloud container by owner key: its ranges and its subnets, so the
        # check tells a range in one of its subnets from one in its unused
        # address space (find_subnet_overlaps).
        cloud_networks: dict[str, dict[str, list]] = {}

        if include_cloud:
            cloud_rows = await _cloud_subnet_resources(db)
            # (owner key of its network, ranges, name) of each cloud subnet.
            subnets_of_networks: list[tuple[str, list[str], str]] = []
            for row in cloud_rows:
                resource_type = str(row.get("resource_type") or "").lower()
                if resource_type not in _CLOUD_SUBNET_TYPES:
                    continue
                cidr = str(row.get("cidr") or "").strip()
                try:
                    net = ipaddress.ip_network(cidr, strict=False)
                    sn = str(net)
                except ValueError:
                    continue
                name = str(row.get("name") or row.get("resource_uid") or "").strip()
                provider = str(row.get("provider") or "")
                metadata = _row_metadata(row)
                # Every range of the resource (an Azure VNet's address
                # prefixes, an AWS VPC's CIDR blocks, a GCP subnet's secondary
                # ranges, the IPv6 ranges), not only its first one: each is a
                # row of the list and is checked for overlaps.
                ranges = _cloud_ranges(sn, metadata)
                for k in dict.fromkeys((r, "") for r in (sn, *ranges)):
                    cloud_keys.add(k)
                    subnet_cloud_count[k] = subnet_cloud_count.get(k, 0) + 1
                    if name:
                        cloud_names.setdefault(k, []).append(name)
                    if provider:
                        cloud_providers.setdefault(k, set()).add(provider)
                account = str(row.get("account_name") or "")
                if resource_type in _CLOUD_CONTAINER_TYPES:
                    owner, _ = _cloud_network_owner(row)
                    if provider in _CLOUD_NETWORK_OF_SUBNET and provider not in _CLOUD_SUBNETS_HOLD_RANGES:
                        cloud_networks.setdefault(owner, {"ranges": [], "subnets": []})["ranges"].extend(ranges)
                    owned_ranges.extend(
                        _cloud_held_ranges(ranges, owner, name, account, provider, str(row.get("resource_type") or ""))
                    )
                elif network_uid := _cloud_network_uid(provider, metadata):
                    owner = ipam_reach.cloud_owner_key(provider, network_uid)
                    subnets_of_networks.append((owner, ranges, name))
                    if provider in _CLOUD_SUBNETS_HOLD_RANGES:
                        # The network has no range of its own: it holds the
                        # ranges of its subnets (a GCP subnet's primary and
                        # secondary ranges).
                        _, network_name = _cloud_network_owner(row)
                        cloud_networks.setdefault(owner, {"ranges": [], "subnets": []})["ranges"].extend(ranges)
                        owned_ranges.extend(_cloud_held_ranges(ranges, owner, network_name, account, provider, "vpc"))
            for owner, ranges, name in subnets_of_networks:
                if owner in cloud_networks:
                    cloud_networks[owner]["subnets"].extend({"subnet": cidr_text, "name": name} for cidr_text in ranges)

        # ── 2b. Topology subnets (Meraki, Cato, FMC, Panorama; vrf="") ─────
        topology_keys: set[tuple[str, str]] = set()
        subnet_topology_count: dict[tuple[str, str], int] = {}
        topology_names: dict[tuple[str, str], list[str]] = {}
        topology_providers: dict[tuple[str, str], set[str]] = {}
        topology_vlans: dict[tuple[str, str], set[str]] = {}

        for row in topology_subnets or []:
            if not isinstance(row, dict):
                continue
            try:
                net = ipaddress.ip_network(str(row.get("cidr") or "").strip(), strict=False)
            except ValueError:
                continue
            # One address (a loopback, a tunnel interface, a host range) is
            # no subnet, as for the interfaces of inventory devices above.
            if net.prefixlen == net.max_prefixlen:
                continue
            sn = str(net)
            k = (sn, "")
            kind = str(row.get("kind") or "")
            name = str(row.get("name") or "").strip()
            site = str(row.get("site_name") or row.get("site_id") or "").strip()
            provider = str(row.get("provider") or "")
            topology_keys.add(k)
            subnet_topology_count[k] = subnet_topology_count.get(k, 0) + 1
            topology_names.setdefault(k, []).append(f"{site} ({name})" if site and name else site or name)
            if provider:
                topology_providers.setdefault(k, set()).add(provider)
            vlan_match = _VLAN_IN_NAME.search(name)
            if vlan_match and kind in ("vlan", "svi", "range"):
                topology_vlans.setdefault(k, set()).add(vlan_match.group(1))
            if kind in OVERLAP_CHECKED_KINDS:
                owned_ranges.append(
                    {
                        "cidr": sn,
                        "owner": ipam_reach.topology_owner_key(row),
                        "label": site,
                        "source": "topology",
                        "provider": provider,
                        "name": name,
                        "in_vpn": row.get("in_vpn"),
                        # A Meraki VLAN advertised into the VPN as another range.
                        "nat_subnet": row.get("vpn_nat_subnet") or "",
                        "kind": kind,
                    }
                )

        overlap_found = find_subnet_overlaps(owned_ranges, reach_rules=reach_rules or (), cloud_networks=cloud_networks)
        subnet_overlap_count: dict[str, int] = overlap_found["subnet_overlap_counts"]
        subnet_reach_counts: dict[str, dict[str, int]] = overlap_found["subnet_reach_counts"]
        no_owners = ipam_reach.reach_counts(())

        # ── 3. External IPAM prefixes (carry their own VRF) ─────────────────
        external_keys: set[tuple[str, str]] = set()
        local_keys: set[tuple[str, str]] = set()
        key_vlans: dict[tuple[str, str], set[str]] = {}
        external_providers: dict[tuple[str, str], set[str]] = {}
        subnet_ext_prefix_count: dict[tuple[str, str], int] = {}
        subnet_ext_alloc_count: dict[tuple[str, str], int] = {}
        alloc_addresses: dict[tuple[str, str], list[_Address]] = {}

        prefix_sql, prefix_params = prefix_scope or ("", ())
        alloc_sql, alloc_params = allocation_scope or ("", ())
        if include_external:
            cursor = await db.execute(
                """SELECT p.subnet, p.vrf, p.vlan, s.provider
                   FROM ipam_prefixes p
                   JOIN ipam_sources s ON s.id = p.source_id
                   WHERE p.subnet != '' AND p.subnet IS NOT NULL"""
                + (f" AND {prefix_sql}" if prefix_sql else ""),  # nosec B608 - scope condition, placeholders only
                tuple(prefix_params),
            )
            ext_prefix_rows = rows_to_list(await cursor.fetchall())
            for row in ext_prefix_rows:
                sn = row["subnet"].strip()
                vrf = (row.get("vrf") or "").strip()
                vlan = (row.get("vlan") or "").strip()
                k = (sn, vrf)
                if vlan:
                    key_vlans.setdefault(k, set()).add(vlan)
                if row["provider"] == "plexus":
                    local_keys.add(k)
                else:
                    external_keys.add(k)
                    external_providers.setdefault(k, set()).add(str(row["provider"] or ""))
                    subnet_ext_prefix_count[k] = subnet_ext_prefix_count.get(k, 0) + 1

            # Every allocation (a row each) counts in the subnet and VRF it
            # names (``prefix_subnet``, ``_vrf_of``), its address in use
            # there, as the subnet detail of that subnet and VRF lists it.
            cursor = await db.execute(
                "SELECT a.prefix_subnet, a.vrf_name, a.address FROM ipam_allocations a"
                + (f" WHERE {alloc_sql}" if alloc_sql else ""),  # nosec B608 - scope condition, placeholders only
                tuple(alloc_params),
            )
            for row in rows_to_list(await cursor.fetchall()):
                k = (str(row.get("prefix_subnet") or ""), _vrf_of(row))
                subnet_ext_alloc_count[k] = subnet_ext_alloc_count.get(k, 0) + 1
                addr = _parse_address(str(row.get("address") or "").split("/")[0])
                if addr is not None:
                    alloc_addresses.setdefault(k, []).append(addr)
                    recorded.add((k[1], int(addr)))

        # ── 3b. Reserved ranges, for the capacity of each subnet ────────────
        cursor = await db.execute("SELECT subnet, start_ip, end_ip FROM ipam_reservations")
        subnet_reserved: dict[str, int] = {}
        reserved_spans: dict[str, list[tuple[int, int]]] = {}
        for row in rows_to_list(await cursor.fetchall()):
            try:
                first = int(ipaddress.ip_address(row["start_ip"]))
                span = int(ipaddress.ip_address(row["end_ip"])) - first + 1
            except ValueError, KeyError, TypeError:
                continue
            sn = str(row.get("subnet") or "")
            subnet_reserved[sn] = subnet_reserved.get(sn, 0) + max(0, span)
            if span > 0:
                reserved_spans.setdefault(sn, []).append((first, first + span - 1))

        # ── 3c. Inventory hosts, each into the subnet that holds it ─────────
        # A host address stored with its prefix names its own subnet.
        stated: dict[int, tuple[str, str]] = {}
        for position, row in enumerate(host_rows):
            raw = row["ip_address"].strip()
            if "/" not in raw:
                continue
            try:
                net = ipaddress.ip_interface(raw).network
            except ValueError:
                continue
            if net.prefixlen < net.max_prefixlen:
                stated[position] = (str(net), _vrf_of(row))
        stated_keys = set(stated.values())
        known_keys = interface_keys | stated_keys | cloud_keys | topology_keys | external_keys | local_keys
        by_vrf: dict[str, list[tuple[Any, tuple[str, str]]]] = {}
        for k in sorted(known_keys):
            try:
                by_vrf.setdefault(k[1], []).append((ipaddress.ip_network(k[0], strict=False), k))
            except ValueError:
                continue
        holding = {vrf: PrefixIndex(entries) for vrf, entries in by_vrf.items()}

        # The integer address of each host per subnet key (the union below).
        host_values: dict[tuple[str, str], set[int]] = {}
        for position, row in enumerate(host_rows):
            ip = row["ip_address"].strip().split("/")[0]
            group = row["group_name"]
            vrf = _vrf_of(row)
            vlan = (row.get("vlan_id") or "").strip()
            addr = _parse_address(ip)
            if addr is None:
                continue
            found = stated.get(position)
            if found is None and vrf in holding:
                found = holding[vrf].match(addr)
            key = found or (_guess_subnet(addr), vrf)
            subnet_hosts.setdefault(key, []).append({"ip": ip, "group": group, "vrf": vrf, "vlan": vlan})
            host_values.setdefault(key, set()).add(int(addr))
            recorded.add((vrf, int(addr)))
            if vlan:
                subnet_vlans.setdefault(key, set()).add(vlan)
            ip_groups.setdefault((vrf, ip), set()).add(group)
            ip_host_count[(vrf, ip)] = ip_host_count.get((vrf, ip), 0) + 1
        if seen and group_id is not None:
            for row in scoped_host_rows:
                if row.get("group_id") != group_id:
                    addr = _parse_address(row["ip_address"].strip().split("/")[0])
                    if addr is not None:
                        recorded.add((_vrf_of(row), int(addr)))

        # A subnet only a guess says exists: the /24 or /64 of hosts that no
        # subnet of any source holds.
        inferred_keys = set(subnet_hosts) - known_keys
        unplaced_hosts = sum(len(subnet_hosts[k]) for k in inferred_keys)
        if not include_inferred:
            for k in inferred_keys:
                del subnet_hosts[k]
                subnet_vlans.pop(k, None)
            inferred_keys = set()

        # ── 3d. Addresses seen live, each into the subnet that holds it ─────
        # Matched like the inventory hosts: the most specific subnet of its
        # VRF, else a listed inferred subnet of its guess. One that no
        # subnet holds is not counted.
        seen_values: dict[tuple[str, str], dict[int, _Address]] = {}
        for vrf, addr in await _seen_addresses(db, group_ids=group_ids) if seen else []:
            seen_key = holding[vrf].match(addr) if vrf in holding else None
            if seen_key is None and inferred_keys:
                guess_key = (_guess_subnet(addr), vrf)
                seen_key = guess_key if guess_key in inferred_keys else None
            if seen_key is not None:
                seen_values.setdefault(seen_key, {})[int(addr)] = addr

        # ── 3e. Device interface addresses, each into the subnet that holds it
        # In use there, recorded or not, of every device (in scope or not):
        # next-IP passes over them (``_interface_addresses_in``). Matched
        # like the seen addresses.
        interface_values: dict[tuple[str, str], set[int]] = {}
        cursor = await db.execute("SELECT address, vrf_name FROM interface_addresses")
        for row in rows_to_list(await cursor.fetchall()):
            iface_addr = _parse_address(row.get("address"))
            if iface_addr is None:
                continue
            vrf = _vrf_of(row)
            iface_key = holding[vrf].match(iface_addr) if vrf in holding else None
            if iface_key is None and inferred_keys:
                guess_key = (_guess_subnet(iface_addr), vrf)
                iface_key = guess_key if guess_key in inferred_keys else None
            if iface_key is not None:
                interface_values.setdefault(iface_key, set()).add(int(iface_addr))

        # ── 4. Merge all (subnet, vrf) keys ─────────────────────────────────
        inventory_keys = interface_keys | stated_keys | inferred_keys
        all_keys: set[tuple[str, str]] = inventory_keys | cloud_keys | external_keys | local_keys | topology_keys
        # A cloud CIDR that inventory hosts or a device interface are in too
        # (cloud subnets have no VRF).
        exact_overlaps = {sn for (sn, v) in (inventory_keys | set(subnet_hosts)) if (sn, "") in cloud_keys and v == ""}

        subnets_out: list[dict] = []
        seen_total = unrecorded_total = 0
        for k in sorted(all_keys):
            sn, vrf = k
            hosts_in = subnet_hosts.get(k, [])
            unique_ips = {h["ip"] for h in hosts_in}
            group_names = sorted({h["group"] for h in hosts_in} | gateway_groups.get(k, set()))
            gateways_all = list(gateway_names.get(k, {}))
            gateways_preview = gateways_all[:preview]
            vlans = sorted(
                subnet_vlans.get(k, set()) | key_vlans.get(k, set()) | topology_vlans.get(k, set()),
                key=lambda v: (not v.isdigit(), int(v) if v.isdigit() else 0, v),
            )
            src_types: list[str] = []
            if k in inventory_keys:
                src_types.append("inventory")
            if k in cloud_keys:
                src_types.append("cloud")
            if k in topology_keys:
                src_types.append("topology")
            if k in local_keys:
                src_types.append("local")
            if k in external_keys:
                src_types.append("external")
            subnet_net: _Network | None
            try:
                subnet_net = ipaddress.ip_network(sn, strict=False)
                version = subnet_net.version
                prefix_length = subnet_net.prefixlen
                total = subnet_net.num_addresses
                usable = max(0, total - 2) if subnet_net.prefixlen < 31 else total
            except ValueError:
                subnet_net = None
                version = prefix_length = 0
                total = usable = 0
            used = len(unique_ips)
            reserved = min(subnet_reserved.get(sn, 0), usable)
            # In use: the hosts, the allocations inside the subnet, the
            # device interface addresses and the seen addresses, each once; one in a reserved range is
            # in use but not counted again in what is left available.
            spans = reserved_spans.get(sn, [])
            seen_here = seen_values.get(k, {})
            in_use = host_values.get(k, set()) | interface_values.get(k, set()) | seen_here.keys()
            if subnet_net is not None:
                in_use |= {int(a) for a in alloc_addresses.get(k, ()) if a.version == version and a in subnet_net}
            in_use_unreserved = sum(1 for v in in_use if not _in_spans(v, spans)) if spans else len(in_use)
            unrecorded = sum(
                1
                for v, a in seen_here.items()
                if (vrf, v) not in recorded and (vrf, str(a)) not in interface_texts and not _in_spans(v, spans)
            )
            seen_total += len(seen_here)
            unrecorded_total += unrecorded
            utilization_pct = round(min(100.0, len(in_use) / usable * 100), 1) if usable else 0.0
            cloud_all = cloud_names.get(k, [])
            cloud_preview = cloud_all[:preview]
            topology_all = topology_names.get(k, [])
            topology_preview = topology_all[:preview]
            subnets_out.append(
                {
                    "subnet": sn,
                    "version": version,
                    "prefix_length": prefix_length,
                    "total_addresses": total,
                    "vrf_name": vrf,
                    "vlan_ids": vlans,
                    "inventory_host_count": len(hosts_in),
                    # The devices with an interface in the subnet: "core-sw-01 (Vlan10)".
                    "gateway_count": len(gateways_all),
                    "gateways_preview": gateways_preview,
                    "gateway_preview_truncated": len(gateways_all) - len(gateways_preview),
                    "inferred": k in inferred_keys,
                    "cloud_resource_count": subnet_cloud_count.get(k, 0),
                    "cloud_providers": sorted(cloud_providers.get(k, set())),
                    "cloud_resource_names_preview": cloud_preview,
                    "cloud_preview_truncated": len(cloud_all) - len(cloud_preview),
                    "topology_count": subnet_topology_count.get(k, 0),
                    "topology_sites_preview": topology_preview,
                    "topology_preview_truncated": len(topology_all) - len(topology_preview),
                    "topology_providers": sorted(topology_providers.get(k, set())),
                    "overlap_count": subnet_overlap_count.get(sn, 0) if vrf == "" else 0,
                    # The owners (sites, VPCs) of exactly this range by reach.
                    "reach_counts": {**no_owners, **(subnet_reach_counts.get(sn, {}) if vrf == "" else {})},
                    "external_prefix_count": subnet_ext_prefix_count.get(k, 0),
                    "external_providers": sorted(p for p in external_providers.get(k, set()) if p),
                    "external_allocation_count": subnet_ext_alloc_count.get(k, 0),
                    "group_names": group_names,
                    "source_types": src_types,
                    "used_count": used,
                    "total_count": usable,
                    "allocated_address_count": used,
                    "seen_address_count": len(seen_here),
                    "unrecorded_address_count": unrecorded,
                    "in_use_address_count": len(in_use),
                    "reserved_address_count": reserved,
                    "available_address_count": max(0, usable - reserved - in_use_unreserved),
                    "utilization_pct": utilization_pct,
                }
            )

        # ── 5. Duplicate IP detection (VRF-aware) ───────────────────────────
        # Same IP in different inventory groups within the same VRF = conflict.
        # Same IP in different VRFs = NOT a conflict.
        duplicates_out: list[dict] = []
        for (vrf, ip), groups in sorted(ip_groups.items()):
            if len(groups) > 1:
                duplicates_out.append(
                    {
                        "ip_address": ip,
                        "vrf_name": vrf,
                        "host_count": ip_host_count[(vrf, ip)],
                        "groups": sorted(groups),
                    }
                )

        # ── 6. Summary ──────────────────────────────────────────────────────
        # The allocations of the subnets listed.
        total_ext_allocs = sum(subnet_ext_alloc_count.get(k, 0) for k in all_keys)
        distinct_vrfs = sorted({vrf for (_, vrf) in all_keys if vrf})
        summary: dict = {
            "inventory_host_count": len(host_rows),
            "total_subnets": len(all_keys),
            "inventory_subnets": len(inventory_keys),
            "inferred_subnets": len(inferred_keys),
            "unplaced_host_count": unplaced_hosts,
            "cloud_subnets": len(cloud_keys),
            "topology_subnets": len(topology_keys),
            "local_subnets": len(local_keys),
            "external_subnets": len(external_keys),
            "duplicate_ip_count": len(duplicates_out),
            "exact_source_overlap_count": len(exact_overlaps),
            # Findings: range groups that are not shared local and nested pairs.
            "overlap_count": overlap_found["overlap_count"],
            "vpn_overlap_count": overlap_found["vpn_overlap_count"],
            "shadowed_overlap_count": overlap_found["shadowed_overlap_count"],
            # Ranges several sites hold, each keeping it local (not findings).
            "shared_local_count": overlap_found["shared_local_count"],
            # Site ranges in a VPC or VNet that are not findings (cloud_ranges).
            "cloud_range_count": overlap_found["cloud_range_count"],
            "external_allocation_count": total_ext_allocs,
            "vrf_names": distinct_vrfs,
            "vrf_count": len(distinct_vrfs),
            # Seen addresses in the subnets listed (each in one subnet).
            "seen_window_days": SEEN_WINDOW_DAYS,
            "seen_address_count": seen_total,
            "unrecorded_address_count": unrecorded_total,
        }
        if group_id is not None:
            summary["group_id"] = group_id

        return {
            "summary": summary,
            "subnets": subnets_out,
            "duplicate_ips": duplicates_out,
            # Each range several owners (sites, VPCs) hold, once, the findings first.
            "range_groups": overlap_found["range_groups"],
            # Ranges inside another owner's range: the first OVERLAP_LIMIT
            # findings, VPN conflicts first; summary.overlap_count counts them
            # with the range groups.
            "overlaps": overlap_found["overlaps"],
            # Site ranges in a VPC or VNet that are not findings: the site sits
            # in the network, or no subnet of it uses the range.
            "cloud_ranges": overlap_found["cloud_ranges"],
        }
    finally:
        await db.close()


async def _cloud_subnet_resources(db: Any) -> list[dict]:
    """The cloud networks and subnets that have a range
    (``_CLOUD_SUBNET_TYPES``), by provider and name, each with its
    ``account_name``: what the overview lists and the drill-down names."""
    marks = ", ".join("?" * len(_CLOUD_SUBNET_TYPES))
    cursor = await db.execute(
        f"""SELECT cr.cidr, cr.name, cr.provider, cr.resource_type, cr.resource_uid, cr.metadata_json,
                   a.name AS account_name
            FROM cloud_resources cr
            LEFT JOIN cloud_accounts a ON a.id = cr.account_id
            WHERE cr.cidr != '' AND cr.cidr IS NOT NULL AND lower(cr.resource_type) IN ({marks})
            ORDER BY cr.provider, cr.name""",  # nosec B608 - placeholders only
        _CLOUD_SUBNET_TYPES,
    )
    return rows_to_list(await cursor.fetchall())


async def get_ipam_subnet_detail(
    subnet: str,
    group_id: int | None = None,
    include_cloud: bool = True,
    include_external: bool = True,
    *,
    group_ids: Iterable[int] | None = None,
    allocation_scope: tuple[str, tuple] | None = None,
    reservations: bool = True,
    mac_details: bool = False,
    vrf: str | None = None,
) -> dict:
    """Return per-subnet utilisation detail: allocations, reservations, available preview.
    The preview also leaves out the addresses next-IP holds (unexpired
    pending allocations of the VRF, ``_pending_addresses``) and, outside a
    named VRF, the DHCP dynamic ranges (``_dhcp_dynamic_spans``), which the
    counts do not.

    ``vrf``: the subnet's VRF ("" the global table), as the overview keys
    its rows: only the inventory hosts, device interface addresses, IPAM
    allocations, ARP rows and prefix records of that VRF (``_vrf_of``)
    count, and DHCP leases, Meraki clients and cloud resources (no VRF) only
    in the global table, so the summary counts what the overview row of the same subnet
    and VRF counts. ``None``: every VRF of the range (a caller that knows no VRF,
    such as ChatOps). Reserved ranges have no VRF: they hold the range in
    every VRF.

    Object scope (``None``: no filter): ``group_ids`` keeps the hosts of
    those inventory groups, ``allocation_scope`` is a SQL condition on the
    allocations (alias ``a``) kept; ``reservations=False`` leaves the
    reserved ranges out. Host and allocation rows carry their ``vrf_name``
    (the VRF their address history is kept under).

    ``cloud_resources``: with ``include_cloud``, the cloud networks and
    subnets (a VPC, a VNet, a subnet of one) that hold exactly this range,
    as the overview counts them (``cloud_resource_count``): matched on
    every range of the resource (``_cloud_ranges``), not only its ``cidr``.
    Cloud resources have no VRF, so a named ``vrf`` has none.

    Addresses seen live (``SEEN_WINDOW_DAYS``): every address row gains
    ``last_seen``, ``seen_via``, ``mac_address`` and ``location`` (the switch
    and access port the MAC was last learned on; MAC and location only with
    ``mac_details``), ``lease`` and ``cloud`` (the holder a lease or a cloud
    resource names, ``_seen_details``), and a seen address that no inventory host, device
    interface or IPAM allocation has and no reserved range holds is a row of
    its own with the ``source_type`` ``seen`` (the summary's
    ``unrecorded_address_count``). The summary counts them as in the
    overview: ``seen_address_count``, ``in_use_address_count`` (hosts,
    allocations and seen addresses, each once), ``utilization_pct``, and
    ``available_address_count`` (usable, neither in use nor reserved). A
    device interface address (``_interface_addresses_in``) is in use."""
    db = await _dbcore.get_db(read_only=True)
    try:
        net = ipaddress.ip_network(subnet, strict=False)
        net_str = str(net)
        prefix_len = net.prefixlen
        pattern = _address_pattern(net)

        # ── Inventory hosts in this subnet ──────────────────────────────────
        # With an inventory group chosen its hosts are listed; every host of
        # the caller's scope still makes a seen address a recorded one.
        scope_sql, scope_params = _group_ids_condition("h.group_id", group_ids)
        scope_and = f" AND {scope_sql}" if scope_sql else ""
        cursor = await db.execute(
            """SELECT h.ip_address, h.hostname, h.group_id, h.vrf_name, g.name AS group_name
               FROM hosts h
               JOIN inventory_groups g ON h.group_id = g.id
               WHERE h.ip_address != '' AND h.ip_address IS NOT NULL"""
            + scope_and,  # nosec B608 - placeholders only
            scope_params,
        )
        all_host_rows = rows_to_list(await cursor.fetchall())

        inv_in_subnet: list[dict] = []
        recorded_values: set[int] = set()
        for row in all_host_rows:
            ip_s = row["ip_address"].strip().split("/")[0]
            host_addr = _parse_address(ip_s, net)
            if host_addr is None or not _in_vrf(row, vrf):
                continue
            recorded_values.add(int(host_addr))
            if group_id is None or row.get("group_id") == group_id:
                inv_in_subnet.append(
                    {
                        "ip": ip_s,
                        "hostname": row["hostname"],
                        "group": row["group_name"],
                        "vrf": _vrf_of(row),
                    }
                )

        # Device interface addresses and IPAM allocations of any prefix in
        # the subnet (and VRF): a seen address among them is recorded.
        cursor = await db.execute(
            """SELECT a.address, a.vrf_name FROM interface_addresses a
               JOIN hosts h ON h.id = a.host_id
               WHERE a.address LIKE ?"""
            + scope_and,  # nosec B608 - placeholders only
            (pattern, *scope_params),
        )
        for row in rows_to_list(await cursor.fetchall()):
            iface_addr = _parse_address(row.get("address"), net)
            if iface_addr is not None and _in_vrf(row, vrf):
                recorded_values.add(int(iface_addr))

        # ── Custom reservations ─────────────────────────────────────────────
        raw_reservations: list[dict] = []
        if reservations:
            cursor = await db.execute(
                "SELECT * FROM ipam_reservations WHERE subnet = ? ORDER BY start_ip",
                (net_str,),
            )
            raw_reservations = rows_to_list(await cursor.fetchall())

        # ── External and local allocations for this prefix ─────────────────
        ext_allocs: list[dict] = []
        alloc_sql, alloc_params = allocation_scope or ("", ())
        if include_external:
            cursor = await db.execute(
                """SELECT a.id, a.address, a.dns_name, a.status, a.description, a.metadata_json,
                          a.vrf_name, a.tenant_id, tn.name AS tenant_name,
                          s.provider, s.name AS source_name
                   FROM ipam_allocations a
                   JOIN ipam_sources s ON s.id = a.source_id
                   LEFT JOIN tenants tn ON tn.id = a.tenant_id
                   WHERE a.prefix_subnet = ?"""
                + (f" AND {alloc_sql}" if alloc_sql else ""),  # nosec B608 - scope condition, placeholders only
                (net_str, *alloc_params),
            )
            ext_allocs = [row for row in rows_to_list(await cursor.fetchall()) if _in_vrf(row, vrf)]
            cursor = await db.execute(
                "SELECT a.address, a.vrf_name FROM ipam_allocations a WHERE a.address LIKE ?"
                + (f" AND {alloc_sql}" if alloc_sql else ""),  # nosec B608 - scope condition, placeholders only
                (pattern, *alloc_params),
            )
            for row in rows_to_list(await cursor.fetchall()):
                alloc_addr = _parse_address(str(row.get("address") or "").split("/")[0], net)
                if alloc_addr is not None and _in_vrf(row, vrf):
                    recorded_values.add(int(alloc_addr))

        # ── Utilisation math ────────────────────────────────────────────────
        if prefix_len >= 31:
            usable = net.num_addresses
        else:
            usable = net.num_addresses - 2  # exclude network + broadcast

        # The addresses reservations cover, as merged ranges: a range is
        # compared, never listed (it can hold a whole IPv6 /64).
        reserved_spans = _merge_spans(_reserved_spans(net, raw_reservations))

        def _is_reserved(ip_text: str) -> bool:
            addr = _parse_address(ip_text)
            return addr is not None and addr.version == net.version and _in_spans(int(addr), reserved_spans)

        reserved_count = sum(last - first + 1 for first, last in reserved_spans)

        # Unique inventory IPs in subnet
        inv_unique_ips: set[str] = {h["ip"] for h in inv_in_subnet}
        # External allocation IPs
        ext_unique_ips: set[str] = set()
        for ea in ext_allocs:
            ip_s = (ea.get("address") or "").strip()
            try:
                if ipaddress.ip_address(ip_s) in net:
                    ext_unique_ips.add(ip_s)
            except ValueError:
                continue

        # Allocated = unique IPs from all sources NOT already counted as reserved
        allocated_ips = {ip for ip in inv_unique_ips | ext_unique_ips if not _is_reserved(ip)}
        allocated_count = len(allocated_ips)

        # ── Addresses seen live (ARP rows of the VRF; leases, Meraki, cloud: global)
        seen = await _seen_details(db, net, group_ids=group_ids, vrf=vrf)
        await _with_locations(seen.values(), group_ids=group_ids, mac_details=mac_details)
        # A device's interface address is in use whether or not a host, an
        # allocation or a sighting records it (next-IP passes over it), of
        # every device, in scope or not.
        interface_held = await _interface_addresses_in(db, net, vrf)
        in_use_values = {int(ipaddress.ip_address(ip)) for ip in inv_unique_ips | ext_unique_ips | interface_held}
        in_use_values |= seen.keys()
        unrecorded = sorted(v for v in seen if v not in recorded_values and not _in_spans(v, reserved_spans))
        in_use_unreserved = sum(1 for v in in_use_values if not _in_spans(v, reserved_spans))
        available_count = max(0, usable - reserved_count - in_use_unreserved)

        # ── Build allocations list ──────────────────────────────────────────
        allocations_out: list[dict] = []

        # Inventory entries (include even if reserved - flag them)
        for h in inv_in_subnet:
            ip_s = h["ip"]
            allocations_out.append(
                {
                    "ip_address": ip_s,
                    "source_type": "inventory",
                    "hostname": h["hostname"],
                    "group_name": h["group"],
                    "description": "",
                    "is_reserved": _is_reserved(ip_s),
                    "allocation_id": None,
                    # The VRF the address history of the row is kept under.
                    "vrf_name": h["vrf"],
                }
            )

        # External allocations
        for ea in ext_allocs:
            ip_s = (ea.get("address") or "").strip()
            provider = ea.get("provider") or ""
            source_type = "local" if provider == "plexus" else "external"
            allocations_out.append(
                {
                    "ip_address": ip_s,
                    "source_type": source_type,
                    "hostname": ea.get("dns_name") or "",
                    "group_name": ea.get("source_name") or "",
                    "description": ea.get("description") or "",
                    # The source's status ("reserved" for a DHCP reservation
                    # an OPNsense collection read; NetBox's statuses).
                    "status": ea.get("status") or "",
                    "is_reserved": _is_reserved(ip_s),
                    "allocation_id": ea.get("id"),
                    "tenant_id": ea.get("tenant_id"),
                    "tenant_name": ea.get("tenant_name"),
                    "vrf_name": _vrf_of(ea),
                }
            )

        # Seen, not recorded: a row of its own, named by its DHCP lease, else
        # by its Meraki client, else by the cloud resource that holds it.
        for value in unrecorded:
            info = seen[value]
            allocations_out.append(
                {
                    "ip_address": info["ip_address"],
                    "source_type": "seen",
                    "hostname": info["dhcp_hostname"] or info["client_name"] or (info["cloud"] or {}).get("name", ""),
                    "group_name": "",
                    "description": "",
                    "status": "",
                    "is_reserved": False,
                    "allocation_id": None,
                }
            )

        # When and where each address was last seen (None: not seen).
        for item in allocations_out:
            row_addr = _parse_address(item["ip_address"], net)
            info = seen.get(int(row_addr)) if row_addr is not None else None
            item["last_seen"] = info["last_seen"] if info else None
            item["seen_via"] = list(info["seen_via"]) if info else []
            item["mac_address"] = info["mac_address"] if info else ""
            item["location"] = info["location"] if info else None
            item["lease"] = info["lease"] if info else None
            item["cloud"] = info["cloud"] if info else None

        # Sort by IP
        def _ip_sort_key(item: dict):
            try:
                return int(ipaddress.ip_address(item["ip_address"]))
            except ValueError:
                return 0

        allocations_out.sort(key=_ip_sort_key)

        # ── Reservations list with address_count ────────────────────────────
        reservations_out: list[dict] = []
        for rsv in raw_reservations:
            try:
                start = ipaddress.ip_address(rsv["start_ip"])
                end = ipaddress.ip_address(rsv["end_ip"])
                addr_count = max(0, int(end) - int(start) + 1)
            except ValueError:
                addr_count = 0
            reservations_out.append(
                {
                    "id": rsv.get("id"),
                    "kind": "custom",
                    "subnet": rsv.get("subnet"),
                    "start_ip": rsv.get("start_ip"),
                    "end_ip": rsv.get("end_ip"),
                    "address_count": addr_count,
                    "reason": rsv.get("reason") or "",
                    "created_by": rsv.get("created_by") or "",
                    "created_at": rsv.get("created_at"),
                }
            )

        # ── Available preview (first N free IPs) ────────────────────────────
        # A live address is not free, whatever the records say, nor one
        # next-IP holds for a caller that has not committed it yet, nor a
        # device's interface address (next-IP passes over all three).
        # Reserved and DHCP dynamic ranges are stepped over whole.
        occupied = inv_unique_ips | ext_unique_ips | await _pending_addresses(db, net, vrf)
        occupied |= interface_held
        skipped = sorted([*reserved_spans, *await _dhcp_dynamic_spans(db, net, vrf)])
        available_preview: list[str] = []
        for addr in _hosts_outside(net, skipped):
            if len(available_preview) >= 20:
                break
            if str(addr) not in occupied and int(addr) not in seen:
                available_preview.append(str(addr))

        summary_out = {
            "subnet": net_str,
            "prefix_length": prefix_len,
            "total_addresses": net.num_addresses,
            "inventory_host_count": len(inv_in_subnet),
            "external_allocation_count": len(ext_allocs),
            "usable_address_count": usable,
            "reserved_address_count": reserved_count,
            "allocated_address_count": allocated_count,
            "seen_address_count": len(seen),
            "unrecorded_address_count": len(unrecorded),
            "in_use_address_count": len(in_use_values),
            "available_address_count": available_count,
            "utilization_pct": round(min(100.0, len(in_use_values) / usable * 100), 1) if usable else 0.0,
            "seen_window_days": SEEN_WINDOW_DAYS,
        }

        # ── Prefix records of exactly this subnet (any source; of the VRF ──
        # when one is given), with tenant
        cursor = await db.execute(
            """SELECT p.id, p.vrf, p.description, p.site, p.vlan, p.tenant_id, tn.name AS tenant_name,
                      s.provider, s.name AS source_name
               FROM ipam_prefixes p
               JOIN ipam_sources s ON s.id = p.source_id
               LEFT JOIN tenants tn ON tn.id = p.tenant_id
               WHERE p.subnet = ?
               ORDER BY s.name, p.vrf, p.id""",
            (net_str,),
        )
        prefixes_out = [
            {
                "id": int(r["id"]),
                "vrf": r["vrf"] or "",
                "description": r["description"] or "",
                "site": r["site"] or "",
                "vlan": r["vlan"] or "",
                "source_name": r["source_name"] or "",
                "provider": r["provider"] or "",
                "tenant_id": r["tenant_id"],
                "tenant_name": r["tenant_name"],
            }
            for r in rows_to_list(await cursor.fetchall())
            if _in_vrf(r, vrf, "vrf")
        ]

        # ── Cloud networks and subnets that hold exactly this range ─────────
        # (keyed with vrf="" in the overview: none in a named VRF).
        cloud_out: list[dict] = []
        if include_cloud and not vrf:
            for row in await _cloud_subnet_resources(db):
                primary = _canonical_network(row.get("cidr"))
                if not primary or net_str not in (primary, *_cloud_ranges(primary, _row_metadata(row))):
                    continue
                cloud_out.append(
                    {
                        "provider": str(row.get("provider") or ""),
                        "name": str(row.get("name") or row.get("resource_uid") or "").strip(),
                        "resource_type": str(row.get("resource_type") or "").lower(),
                        "account_name": str(row.get("account_name") or ""),
                    }
                )

        return {
            "subnet": net_str,
            "summary": summary_out,
            "prefixes": prefixes_out,
            "cloud_resources": cloud_out,
            "allocations": allocations_out,
            "reservations": reservations_out,
            "available_preview": available_preview,
        }
    finally:
        await db.close()


async def list_ipam_known_subnets(topology_subnets: list[dict] | None) -> list[dict]:
    """Every subnet IPAM knows, of every VRF and namespace: the subnets
    ``get_ipam_overview`` lists by default, without their counts. The
    networks inventory devices have an interface address in and the network
    of a host address stored with its prefix (never a /32 or /128), the
    cloud networks and their subnets with every range of each
    (``_cloud_ranges``: a VNet's other address prefixes, a VPC's secondary
    CIDR blocks, a GCP subnet's secondary ranges, the IPv6 ranges), the
    ``topology_subnets`` rows (as for the overview; ``None`` leaves topology
    out) and the prefixes of every
    IPAM source, Plexus's own included. A subnet only guessed from host
    addresses (``inferred``) is not one.

    Each row is ``{"subnet", "vrf", "namespace_id"}``, once per subnet, VRF
    and namespace, sorted. A prefix is in its own namespace; any other
    subnet is in the namespace of its VRF's record, else Global (1), as a
    prefix defined in that VRF would be. Cloud and topology subnets have no
    VRF. Aggregate usage and the next free subnet
    (``netcontrol.routes.ipam_model``) both count these, so they agree."""
    found: set[tuple[str, str, int | None]] = set()

    def add(raw: object, vrf: object, namespace_id: int | None = None, *, one_address: bool = True) -> None:
        try:
            net = ipaddress.ip_network(str(raw or "").strip(), strict=False)
        except ValueError:
            return
        if not one_address and net.prefixlen == net.max_prefixlen:
            return
        found.add((str(net), str(vrf or "").strip(), namespace_id))

    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT a.network, a.vrf_name FROM interface_addresses a
               JOIN hosts h ON h.id = a.host_id JOIN inventory_groups g ON h.group_id = g.id
               WHERE a.network != ''"""
        )
        for row in rows_to_list(await cursor.fetchall()):
            add(row.get("network"), row.get("vrf_name"), one_address=False)
        cursor = await db.execute(
            """SELECT h.ip_address, h.vrf_name FROM hosts h JOIN inventory_groups g ON h.group_id = g.id
               WHERE h.ip_address LIKE '%/%'"""
        )
        for row in rows_to_list(await cursor.fetchall()):
            try:
                stated = ipaddress.ip_interface(str(row["ip_address"]).strip()).network
            except ValueError:
                continue
            add(stated, row.get("vrf_name"), one_address=False)
        cursor = await db.execute(
            "SELECT cidr, resource_type, metadata_json FROM cloud_resources WHERE cidr != '' AND cidr IS NOT NULL"
        )
        for row in rows_to_list(await cursor.fetchall()):
            if str(row.get("resource_type") or "").lower() in _CLOUD_SUBNET_TYPES:
                add(row.get("cidr"), "")
                for extra in _cloud_ranges(str(row.get("cidr") or ""), _row_metadata(row)):
                    add(extra, "")
        for row in topology_subnets or []:
            if isinstance(row, dict):
                add(row.get("cidr"), "", one_address=False)
        cursor = await db.execute(
            "SELECT subnet, vrf, namespace_id FROM ipam_prefixes WHERE subnet != '' AND subnet IS NOT NULL"
        )
        for row in rows_to_list(await cursor.fetchall()):
            add(row.get("subnet"), row.get("vrf"), int(row.get("namespace_id") or GLOBAL_NAMESPACE_ID))
        cursor = await db.execute("SELECT name, namespace_id FROM vrfs ORDER BY id")
        vrf_namespaces: dict[str, int] = {}
        for row in rows_to_list(await cursor.fetchall()):
            vrf_namespaces.setdefault(str(row["name"]).strip(), int(row["namespace_id"] or GLOBAL_NAMESPACE_ID))
    finally:
        await db.close()
    rows = {
        (subnet, vrf, namespace_id if namespace_id is not None else vrf_namespaces.get(vrf, GLOBAL_NAMESPACE_ID))
        for subnet, vrf, namespace_id in found
    }
    return [{"subnet": s, "vrf": v, "namespace_id": n} for s, v, n in sorted(rows)]


def _serialize_ipam_source(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "provider": row.get("provider"),
        "name": row.get("name"),
        "base_url": row.get("base_url") or "",
        "auth_type": row.get("auth_type") or "",
        "sync_scope": row.get("sync_scope") or "",
        "notes": row.get("notes") or "",
        "enabled": bool(row.get("enabled")),
        "push_enabled": bool(row.get("push_enabled", 0)),
        "verify_tls": bool(row.get("verify_tls", 1)),
        "auto_reconcile": bool(row.get("auto_reconcile", 0)),
        "last_sync_at": row.get("last_sync_at"),
        "last_sync_status": row.get("last_sync_status") or "never",
        "last_sync_message": row.get("last_sync_message") or "",
        "created_by": row.get("created_by") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "prefix_count": int(row.get("prefix_count") or 0),
        "allocation_count": int(row.get("allocation_count") or 0),
        "has_auth_config": bool(row.get("auth_config_enc")),
    }


async def list_ipam_sources(
    provider: str | None = None,
    enabled_only: bool = False,
) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses: list[str] = []
        params: list = []
        if provider:
            clauses.append("s.provider = ?")
            params.append(provider)
        if enabled_only:
            clauses.append("s.enabled = 1")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        cursor = await db.execute(
            f"""SELECT s.*,
                       (SELECT COUNT(*) FROM ipam_prefixes p WHERE p.source_id = s.id) AS prefix_count,
                       (SELECT COUNT(*) FROM ipam_allocations a WHERE a.source_id = s.id) AS allocation_count
                FROM ipam_sources s
                {where}
                ORDER BY s.provider ASC, s.name ASC""",
            tuple(params),
        )
        return [_serialize_ipam_source(dict(r)) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def create_ipam_source(
    provider: str,
    name: str,
    base_url: str = "",
    auth_type: str = "none",
    auth_config: dict | None = None,
    sync_scope: str = "",
    notes: str = "",
    enabled: bool = True,
    push_enabled: bool = False,
    verify_tls: bool = True,
    created_by: str = "",
    auto_reconcile: bool = False,
) -> dict | None:
    from routes.crypto import encrypt as _enc

    auth_config_enc = ""
    if auth_config:
        auth_config_enc = _enc(json.dumps(auth_config, separators=(",", ":")))

    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO ipam_sources
               (provider, name, base_url, auth_type, auth_config_enc,
                sync_scope, notes, enabled, push_enabled, verify_tls, created_by, auto_reconcile)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                provider,
                name,
                base_url,
                auth_type,
                auth_config_enc,
                sync_scope,
                notes,
                int(bool(enabled)),
                int(bool(push_enabled)),
                int(bool(verify_tls)),
                created_by,
                int(bool(auto_reconcile)),
            ),
        )
        await db.commit()
        return await get_ipam_source(cursor.lastrowid)
    finally:
        await db.close()


async def get_ipam_source(source_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT s.*,
                      (SELECT COUNT(*) FROM ipam_prefixes p WHERE p.source_id = s.id) AS prefix_count,
                      (SELECT COUNT(*) FROM ipam_allocations a WHERE a.source_id = s.id) AS allocation_count
               FROM ipam_sources s
               WHERE s.id = ?""",
            (source_id,),
        )
        row = await cursor.fetchone()
        return _serialize_ipam_source(dict(row)) if row else None
    finally:
        await db.close()


async def get_ipam_source_auth_config(source_id: int) -> dict:
    """Return the decrypted auth_config dict for an IPAM source."""
    from routes.crypto import decrypt as _dec

    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT auth_config_enc FROM ipam_sources WHERE id = ?",
            (source_id,),
        )
        row = await cursor.fetchone()
        if not row or not row[0]:
            return {}
        try:
            return json.loads(_dec(row[0]))
        except Exception:
            return {}
    finally:
        await db.close()


async def update_ipam_source(source_id: int, **kwargs) -> dict | None:
    from routes.crypto import encrypt as _enc

    allowed = {
        "provider",
        "name",
        "base_url",
        "auth_type",
        "sync_scope",
        "notes",
        "enabled",
        "push_enabled",
        "verify_tls",
        "auto_reconcile",
        "last_sync_at",
        "last_sync_status",
        "last_sync_message",
    }
    sets: list[str] = []
    vals: list = []

    # Handle auth_config dict separately (needs encryption)
    auth_config = kwargs.pop("auth_config", None)
    if auth_config is not None:
        enc = _enc(json.dumps(auth_config, separators=(",", ":")))
        sets.append("auth_config_enc = ?")
        vals.append(enc)

    for key, value in kwargs.items():
        if key not in allowed or value is None:
            continue
        if key in ("enabled", "push_enabled", "verify_tls", "auto_reconcile"):
            value = int(bool(value))
        sets.append(f"{key} = ?")
        vals.append(value)

    if not sets:
        return await get_ipam_source(source_id)

    sets.append("updated_at = datetime('now')")
    db = await _dbcore.get_db()
    try:
        sql, sql_params = _safe_dynamic_update("ipam_sources", sets, vals, "id = ?", source_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return await get_ipam_source(source_id)
    finally:
        await db.close()


async def delete_ipam_source(source_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM ipam_sources WHERE id = ?", (source_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def replace_ipam_source_snapshot(
    source_id: int,
    prefixes: list[dict],
    allocations: list[dict],
    sync_status: str = "success",
    sync_message: str = "",
) -> dict:
    """Replace all prefixes/allocations for a source and update sync status."""
    db = await _dbcore.get_db()
    try:
        # Clear existing snapshot data
        await db.execute("DELETE FROM ipam_prefixes WHERE source_id = ?", (source_id,))
        await db.execute("DELETE FROM ipam_allocations WHERE source_id = ?", (source_id,))

        prefix_count = 0
        for pref in prefixes:
            subnet = (pref.get("subnet") or "").strip()
            if not subnet:
                continue
            external_id = str(pref.get("external_id") or pref.get("id") or "")
            await db.execute(
                """INSERT OR IGNORE INTO ipam_prefixes
                   (source_id, external_id, subnet, description, vrf, vlan, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    source_id,
                    external_id,
                    subnet,
                    pref.get("description") or "",
                    pref.get("vrf") or "",
                    str(pref.get("vlan") or ""),
                    json.dumps(pref.get("metadata") or {}, separators=(",", ":")),
                ),
            )
            prefix_count += 1

        # Build a (subnet -> {vrf, vlan}) map to inherit context for allocations
        # whose source data does not carry VRF/VLAN explicitly.
        prefix_ctx: dict[str, dict[str, str]] = {}
        for pref in prefixes:
            sn = (pref.get("subnet") or "").strip()
            if not sn:
                continue
            prefix_ctx.setdefault(
                sn,
                {
                    "vrf": str(pref.get("vrf") or ""),
                    "vlan": str(pref.get("vlan") or ""),
                },
            )

        alloc_count = 0
        for alloc in allocations:
            address = (alloc.get("address") or "").strip()
            if not address:
                continue
            prefix_subnet = (alloc.get("prefix_subnet") or "").strip()
            ctx = prefix_ctx.get(prefix_subnet, {})
            vrf_name = str(alloc.get("vrf") or alloc.get("vrf_name") or ctx.get("vrf") or "")
            vlan_id = str(alloc.get("vlan") or alloc.get("vlan_id") or ctx.get("vlan") or "")
            await db.execute(
                """INSERT OR IGNORE INTO ipam_allocations
                   (source_id, prefix_subnet, address, dns_name, status, description,
                    vrf_name, vlan_id, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    source_id,
                    prefix_subnet,
                    address,
                    alloc.get("dns_name") or "",
                    alloc.get("status") or "",
                    alloc.get("description") or "",
                    vrf_name,
                    vlan_id,
                    json.dumps(alloc.get("metadata") or {}, separators=(",", ":")),
                ),
            )
            alloc_count += 1

        now_iso = datetime.now(UTC).isoformat()
        await db.execute(
            """UPDATE ipam_sources
               SET last_sync_at = ?,
                   last_sync_status = ?,
                   last_sync_message = ?,
                   updated_at = ?
               WHERE id = ?""",
            (now_iso, sync_status, sync_message, now_iso, source_id),
        )
        await db.commit()
    finally:
        await db.close()
    await ensure_vrfs(
        [str(p.get("vrf") or "") for p in prefixes]
        + [str(a.get("vrf") or a.get("vrf_name") or "") for a in allocations],
        "discovered",
    )
    return {"prefixes": prefix_count, "allocations": alloc_count}


async def set_ipam_source_sync_status(
    source_id: int,
    status: str,
    message: str = "",
) -> None:
    """Update only the sync status fields of an IPAM source."""
    db = await _dbcore.get_db()
    try:
        now_iso = datetime.now(UTC).isoformat()
        await db.execute(
            """UPDATE ipam_sources
               SET last_sync_status = ?,
                   last_sync_message = ?,
                   last_sync_at = ?,
                   updated_at = ?
               WHERE id = ?""",
            (status, message, now_iso, now_iso, source_id),
        )
        await db.commit()
    finally:
        await db.close()


async def list_ipam_reservations(subnet: str | None = None) -> list[dict]:
    """Custom reservations of a subnet (``None``: of every subnet)."""
    if subnet is None:
        db = await _dbcore.get_db(read_only=True)
        try:
            cursor = await db.execute("SELECT * FROM ipam_reservations ORDER BY subnet, start_ip")
            return rows_to_list(await cursor.fetchall())
        finally:
            await db.close()
    try:
        net = ipaddress.ip_network(subnet, strict=False)
        subnet_key = str(net)
    except ValueError:
        subnet_key = subnet

    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM ipam_reservations WHERE subnet = ? ORDER BY start_ip",
            (subnet_key,),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def create_ipam_reservation(
    subnet: str,
    start_ip: str,
    end_ip: str,
    reason: str = "",
    created_by: str = "",
) -> dict | None:
    try:
        net = ipaddress.ip_network(subnet, strict=False)
        subnet_key = str(net)
    except ValueError:
        subnet_key = subnet

    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO ipam_reservations (subnet, start_ip, end_ip, reason, created_by)
               VALUES (?, ?, ?, ?, ?)""",
            (subnet_key, start_ip, end_ip, reason, created_by),
        )
        await db.commit()
        rsv_id = cursor.lastrowid
        cursor2 = await db.execute("SELECT * FROM ipam_reservations WHERE id = ?", (rsv_id,))
        row = await cursor2.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def delete_ipam_reservation(reservation_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM ipam_reservations WHERE id = ?", (reservation_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def get_or_create_builtin_ipam_source() -> dict:
    """Return the built-in Plexus IPAM source, creating it idempotently on first call."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT * FROM ipam_sources WHERE provider = 'plexus' LIMIT 1")
        row = await cursor.fetchone()
        if row:
            return _serialize_ipam_source(dict(row))
    finally:
        await db.close()
    # Create the built-in source
    return await create_ipam_source(
        provider="plexus",
        name="Plexus (Built-in)",
        base_url="",
        auth_type="none",
        auth_config={},
        sync_scope="",
        notes="Managed directly by Plexus. Subnets and allocations defined here are authoritative.",
        enabled=True,
        verify_tls=True,
        created_by="system",
    )


@tracks_changes("prefix", "create")
async def create_ipam_prefix(
    source_id: int,
    subnet: str,
    description: str = "",
    vrf: str = "",
    notes: str = "",
    tenant_id: int | None = None,
    namespace_id: int = 1,
    *,
    return_existing: bool = True,
) -> dict | None:
    """Create a manually-defined subnet prefix under the given IPAM source
    (owned by ``tenant_id`` when given) in a namespace (default 1, Global).
    A prefix is one per source, namespace, VRF and subnet: an existing one
    is returned as it is unless ``return_existing`` is false, in which
    case a conflicting insert returns None."""
    try:
        net = ipaddress.ip_network(subnet, strict=False)
        subnet_key = str(net)
    except ValueError:
        return None

    db = await _dbcore.get_db()
    try:
        # The external id is the subnet; the same subnet in another
        # namespace or VRF of the source gets a qualified one.
        cursor = await db.execute(
            "SELECT 1 FROM ipam_prefixes WHERE source_id = ? AND external_id = ? AND subnet = ? "
            "AND NOT (namespace_id = ? AND vrf = ?)",
            (source_id, subnet_key, subnet_key, int(namespace_id), vrf),
        )
        external_id = subnet_key if await cursor.fetchone() is None else f"{subnet_key}|ns={namespace_id}|vrf={vrf}"
        cursor = await db.execute(
            """INSERT OR IGNORE INTO ipam_prefixes
               (source_id, external_id, subnet, description, vrf, metadata_json, tenant_id, namespace_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                source_id,
                external_id,
                subnet_key,
                description,
                vrf,
                json.dumps({"notes": notes}),
                tenant_id,
                int(namespace_id),
            ),
        )
        await db.commit()
        prefix_id = cursor.lastrowid
        if not prefix_id and not return_existing:
            return None
        if vrf:
            await ensure_vrfs([vrf], "manual")
        if not prefix_id:
            # Already existed - fetch it
            cursor2 = await db.execute(
                "SELECT * FROM ipam_prefixes WHERE source_id = ? AND subnet = ? AND namespace_id = ? AND vrf = ? "
                "LIMIT 1",
                (source_id, subnet_key, int(namespace_id), vrf),
            )
            row = await cursor2.fetchone()
            return dict(row) if row else None
        cursor3 = await db.execute("SELECT * FROM ipam_prefixes WHERE id = ?", (prefix_id,))
        row = await cursor3.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def get_ipam_prefix(prefix_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM ipam_prefixes WHERE id = ?", (prefix_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await db.close()


async def _update_columns(table: str, row_id: int, columns: dict[str, str | None]) -> bool:
    """Set the given text columns (``None`` values are left alone) of one
    row of ``table`` (a fixed IPAM table name). ``False`` when the row does
    not exist."""
    changes = {k: v for k, v in columns.items() if v is not None}
    db = await _dbcore.get_db()
    try:
        if not changes:
            cursor = await db.execute(f"SELECT 1 FROM {table} WHERE id = ?", (int(row_id),))  # nosec B608 - fixed table names
            return await cursor.fetchone() is not None
        sql, params = _safe_dynamic_update(
            table, [f"{k} = ?" for k in changes], list(changes.values()), "id = ?", int(row_id)
        )
        cursor = await db.execute(sql, params)
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


@tracks_changes("prefix", "update", id_arg="prefix_id")
async def update_ipam_prefix(
    prefix_id: int,
    *,
    description: str | None = None,
    site: str | None = None,
    vlan: str | None = None,
) -> dict | None:
    """Change a prefix's description, site name and VLAN text; ``None``
    leaves a value as it is. Returns the row, ``None`` when it does not
    exist. The subnet and VRF never change (they are the prefix's key)."""
    found = await _update_columns("ipam_prefixes", prefix_id, {"description": description, "site": site, "vlan": vlan})
    return await get_ipam_prefix(prefix_id) if found else None


@tracks_changes("prefix", "delete", id_arg="prefix_id")
async def delete_ipam_prefix(prefix_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM ipam_prefixes WHERE id = ?", (prefix_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


@tracks_changes("ip_address", "create")
async def create_local_ipam_allocation(
    source_id: int,
    subnet: str,
    address: str,
    hostname: str = "",
    description: str = "",
    created_by: str = "",
    vrf_name: str = "",
    tenant_id: int | None = None,
    *,
    return_existing: bool = True,
) -> dict | None:
    """Manually record an IP address allocation within a subnet (in
    ``vrf_name``, ``""`` for the global table; owned by ``tenant_id`` when
    given), under the address's canonical text. An address is allocated
    once per source and VRF: the existing allocation of the address in that
    VRF is returned as it is, or ``None`` with ``return_existing=False``
    (a caller that answers a conflict). ``None`` too for a subnet or
    address that does not parse. Its address history is kept in its VRF,
    and a VRF name with no VRF record yet gets one."""
    try:
        net = ipaddress.ip_network(subnet, strict=False)
        subnet_key = str(net)
        address = str(ipaddress.ip_address(address.strip()))
    except ValueError:
        return None
    vrf_name = (vrf_name or "").strip()

    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT OR IGNORE INTO ipam_allocations
               (source_id, prefix_subnet, address, dns_name, status, description, metadata_json, vrf_name,
                tenant_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                source_id,
                subnet_key,
                address,
                hostname,
                "active",
                description,
                json.dumps({"created_by": created_by}),
                vrf_name,
                tenant_id,
            ),
        )
        await db.commit()
        # An ignored insert (address already allocated for this source in
        # this VRF) must not record history. rowcount is 0 for it on both
        # engines; lastrowid is None on Postgres but stale (the connection's
        # previous insert) on SQLite, so it can't be trusted alone.
        alloc_id = cursor.lastrowid if cursor.rowcount > 0 else None
        if not alloc_id:
            if not return_existing:
                return None
            cursor2 = await db.execute(
                "SELECT * FROM ipam_allocations WHERE source_id = ? AND vrf_name = ? AND address = ? LIMIT 1",
                (source_id, vrf_name, address),
            )
            row = await cursor2.fetchone()
            return dict(row) if row else None
        cursor3 = await db.execute("SELECT * FROM ipam_allocations WHERE id = ?", (alloc_id,))
        row = await cursor3.fetchone()
        result = dict(row) if row else None
    finally:
        await db.close()
    if result and vrf_name:
        await ensure_vrfs([vrf_name], "manual")
    if result:
        try:
            await record_ip_assignment(
                address=address,
                hostname=hostname or "",
                vrf_name=_vrf_of(result),
                source_type="ipam_allocation",
                source_ref=str(result.get("id") or ""),
                recorded_by=created_by or "",
                note=description or "",
            )
        except Exception as exc:
            _LOGGER.warning(
                "Failed to record IP assignment for IPAM allocation %s (%s): %s",
                result.get("id"),
                address,
                exc,
            )
    return result


@tracks_changes("ip_address", "update", id_arg="allocation_id")
async def update_ipam_allocation(
    allocation_id: int,
    *,
    dns_name: str | None = None,
    description: str | None = None,
    prefix_subnet: str | None = None,
    vrf_name: str | None = None,
    updated_by: str = "",
) -> dict | None:
    """Change an allocation's DNS name, description, prefix and VRF; ``None``
    leaves a value as it is. Returns the row, ``None`` when it does not
    exist. The address never changes (it is the allocation's key). A new DNS
    name goes into the address history (recorded by ``updated_by``)."""
    before = await get_ipam_allocation(allocation_id)
    found = await _update_columns(
        "ipam_allocations",
        allocation_id,
        {"dns_name": dns_name, "description": description, "prefix_subnet": prefix_subnet, "vrf_name": vrf_name},
    )
    if not found:
        return None
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM ipam_allocations WHERE id = ?", (int(allocation_id),))
        result = row_to_dict(await cursor.fetchone())
    finally:
        await db.close()
    if result and before and dns_name is not None:
        try:
            await _record_allocation_rename(before, result, updated_by)
        except Exception as exc:
            _LOGGER.warning(
                "Failed to record IP assignment for IPAM allocation %s (%s): %s",
                allocation_id,
                result.get("address"),
                exc,
            )
    return result


async def _record_allocation_rename(before: dict, after: dict, recorded_by: str) -> None:
    """Put an allocation's new DNS name in its address history. The same name
    sent again records it too when the open entry is this allocation's and
    still has the old name (the app stopped between the two writes)."""
    name = after.get("dns_name") or ""
    address = after.get("address") or ""
    vrf_name = _vrf_of(after)
    source_ref = str(after.get("id") or "")
    if name == (before.get("dns_name") or ""):
        history = await get_ip_history(address, vrf_name)
        if not any(
            h["ended_at"] is None
            and h["source_type"] == "ipam_allocation"
            and h["source_ref"] == source_ref
            and h["hostname"] != name
            for h in history
        ):
            return
    await record_ip_assignment(
        address=address,
        hostname=name,
        vrf_name=vrf_name,
        source_type="ipam_allocation",
        source_ref=source_ref,
        recorded_by=recorded_by,
        note=after.get("description") or "",
    )


@tracks_changes("ip_address", "delete", id_arg="allocation_id")
async def delete_ipam_allocation(allocation_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cur = await db.execute(
            "SELECT address, vrf_name FROM ipam_allocations WHERE id = ?",
            (allocation_id,),
        )
        prior = await cur.fetchone()
        prior_d = dict(prior) if prior else {}
        cursor = await db.execute("DELETE FROM ipam_allocations WHERE id = ?", (allocation_id,))
        await db.commit()
        deleted = cursor.rowcount > 0
    finally:
        await db.close()
    if deleted and prior_d.get("address"):
        try:
            await record_ip_release(
                address=prior_d["address"],
                vrf_name=(prior_d.get("vrf_name") or "").strip(),
                note="ipam allocation deleted",
            )
        except Exception as exc:
            _LOGGER.warning(
                "Failed to record IP release for deleted IPAM allocation %s (%s): %s",
                allocation_id,
                prior_d.get("address"),
                exc,
            )
    return deleted


_PREFIX_RECORD_SELECT = """
    SELECT p.id, p.source_id, p.subnet, p.description, p.status, p.vrf, p.tenant, p.site, p.vlan,
           p.discovered_at, p.updated_at, p.tenant_id, p.namespace_id, s.provider, s.name AS source_name
    FROM ipam_prefixes p JOIN ipam_sources s ON s.id = p.source_id
    WHERE p.subnet IS NOT NULL AND p.subnet <> ''
"""
_ALLOCATION_RECORD_SELECT = """
    SELECT a.id, a.source_id, a.prefix_subnet, a.address, a.dns_name, a.status, a.description,
           a.vrf_name, a.vlan_id, a.discovered_at, a.tenant_id, s.provider, s.name AS source_name
    FROM ipam_allocations a JOIN ipam_sources s ON s.id = a.source_id
"""
_RECORD_IN_LIMIT = 1000


async def list_ipam_prefix_records(source_id: int | None = None) -> list[dict]:
    """Every IPAM prefix row (local and synced) with its source's
    ``provider`` and ``source_name``; never ``metadata_json``. Only those of
    source ``source_id`` when it is given."""
    where = ""
    params: tuple[int, ...] = ()
    if source_id is not None:
        where, params = " AND p.source_id = ?", (int(source_id),)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_PREFIX_RECORD_SELECT + where + " ORDER BY p.subnet, p.id", params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_ipam_allocation_records(
    *,
    prefix_subnets: list[str] | None = None,
    address: str | None = None,
    vrf_name: str | None = None,
    provider: str | None = None,
    allocated_before: datetime | None = None,
    scope_condition: tuple[str, tuple] = ("", ()),
    limit: int | None = None,
    offset: int = 0,
) -> list[dict]:
    """IPAM address allocations with their source's ``provider`` and
    ``source_name`` (never ``metadata_json``), by address and id: those of
    the given ``prefix_subnets`` (``[]``: none), only ``address`` when it
    is given, only those of VRF ``vrf_name`` (``""``: no VRF), every one
    when none is; only those of a source of ``provider``, and only those
    recorded before ``allocated_before``, when given. ``scope_condition``:
    an object scope SQL condition on alias ``a`` (``object_scope.sql_condition("ipam_allocation", ...)``).
    ``limit``/``offset`` page after every condition (not with
    ``prefix_subnets``)."""
    if prefix_subnets is not None and not prefix_subnets:
        return []
    if limit is not None and prefix_subnets is not None:
        raise ValueError("limit cannot be combined with prefix_subnets")
    clauses: list[str] = []
    params: list[Any] = []
    if address is not None:
        clauses.append("a.address = ?")
        params.append(address)
    if vrf_name is not None:
        clauses.append("COALESCE(a.vrf_name, '') = ?")
        params.append(vrf_name)
    if provider is not None:
        clauses.append("s.provider = ?")
        params.append(provider)
    if allocated_before is not None:
        older, older_params = _time_compare("a.discovered_at", "<", allocated_before)
        clauses.append(older)
        params.extend(older_params)
    if scope_condition[0]:
        clauses.append(scope_condition[0])
        params.extend(scope_condition[1])
    page_sql = ""
    page_params: tuple[int, ...] = ()
    if limit is not None:
        page_sql, page_params = " LIMIT ? OFFSET ?", (int(limit), max(0, int(offset)))
    batches: list[list[str]] = [[]]
    if prefix_subnets is not None:
        wanted = sorted(set(prefix_subnets))
        batches = [wanted[i : i + _RECORD_IN_LIMIT] for i in range(0, len(wanted), _RECORD_IN_LIMIT)]
    out: list[dict] = []
    db = await _dbcore.get_db(read_only=True)
    try:
        for batch in batches:
            where = list(clauses)
            if batch:
                where.append(f"a.prefix_subnet IN ({','.join('?' * len(batch))})")
            sql = _ALLOCATION_RECORD_SELECT + (" WHERE " + " AND ".join(where) if where else "")
            sql += " ORDER BY a.address, a.id" + page_sql
            cursor = await db.execute(sql, (*params, *batch, *page_params))  # nosec B608 - placeholders only
            out.extend(rows_to_list(await cursor.fetchall()))
    finally:
        await db.close()
    return out


# ── Allocations that may be free to reclaim ──────────────────────────────────
# How far back each source of ``_seen_filters`` can answer:
#   - arp_table: one row per device, VRF and address with its newest
#     ``last_seen``; no age limit, a row goes only with its device.
#   - meraki_clients: refreshed in place, until an admin runs the MAC tracking
#     cleanup (``cleanup_stale_meraki_clients``, 30 days unless told another
#     number), which records what it removed up to.
#   - dhcp_leases and cloud_resources: only what the last sync or discovery of
#     each server or account found (``SEEN_CURRENT_ONLY``). A lease that ended
#     before it left no trace, whatever the window, so no limit in days could
#     make up for that: callers are told instead.
# So nothing is promised beyond the 30 days a cleanup keeps by default (one
# that ran before Plexus recorded it is unknown), and less after a shorter one.
SEEN_KEPT_DAYS = 30
SEEN_CURRENT_ONLY = ("dhcp", "cloud")


async def seen_days_kept() -> int:
    """The longest window, in whole days, for which no sighting has been
    pruned (at least 1)."""
    from routes.db.meraki import CLIENTS_REMOVED_BEFORE

    stored = await _dbcore.get_auth_setting(CLIENTS_REMOVED_BEFORE)
    if not stored:
        return SEEN_KEPT_DAYS
    removed_before = datetime.strptime(stored["before"], _CLIENT_STAMP).replace(tzinfo=UTC)
    return max(1, min(SEEN_KEPT_DAYS, (datetime.now(UTC) - removed_before).days))


def _vrfs_by_address(pairs: Iterable[tuple[str, _Address]]) -> dict[_Address, set[str]]:
    found: dict[_Address, set[str]] = {}
    for vrf, addr in pairs:
        found.setdefault(addr, set()).add(vrf)
    return found


def _may_be_in_vrf(vrf: str, vrfs: Iterable[str]) -> bool:
    """Whether a record in one of ``vrfs`` may be the address of ``vrf``: a
    blank VRF on either side is often one nobody recorded, so only two
    different names keep them apart."""
    return any(not vrf or not other or other == vrf for other in vrfs)


async def list_reclaimable_allocations(
    days: int,
    *,
    scope_condition: tuple[str, tuple] = ("", ()),
    group_ids: Iterable[int] | None = None,
) -> dict:
    """``allocations``: the local allocations (the built-in source's)
    recorded more than ``days`` days ago whose address no source saw in that
    time (``_seen_filters``) and no inventory host, device interface or
    recorded virtual machine has, by address; and ``silent_subnets``, how many subnets of such allocations
    were left out because nothing at all was seen in them (in their VRF):
    there Plexus may simply not be looking. ``current_only``:
    ``SEEN_CURRENT_ONLY``.

    ``scope_condition`` (as for ``list_ipam_allocation_records``) picks the
    allocations listed. They are judged by every device and sighting, in
    scope or not: an address in use elsewhere must not look free.

    Each one's ``last_seen`` is its newest sighting still stored (all of
    them older than ``days``; ``None``: none). It is shown to the caller, so
    ``group_ids`` (as for ``_seen_filters``) limits it to what they may see."""
    candidates = await list_ipam_allocation_records(
        provider="plexus", allocated_before=_days_ago(days), scope_condition=scope_condition
    )
    if not candidates:
        return {"allocations": [], "silent_subnets": 0, "current_only": list(SEEN_CURRENT_ONLY)}
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT host_id, interface, address, vrf_name FROM interface_addresses")
        interfaces = rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            "SELECT ip_address, vrf_name FROM hosts WHERE ip_address != '' AND ip_address IS NOT NULL"
        )
        hosts = rows_to_list(await cursor.fetchall())
        # The other addresses of a device, learned over SNMP: all there is of
        # one without a stored configuration. They have no VRF.
        cursor = await db.execute("SELECT ip_address FROM host_ip_aliases")
        hosts += rows_to_list(await cursor.fetchall())
        # A recorded virtual machine: its primary addresses (no VRF, so they
        # may be in any) and those of its interfaces, in the interface's VRF.
        cursor = await db.execute(
            """SELECT primary_ip4 AS ip_address, '' AS vrf_name FROM virtual_machines WHERE primary_ip4 != ''
               UNION ALL
               SELECT primary_ip6, '' FROM virtual_machines WHERE primary_ip6 != ''
               UNION ALL
               SELECT a.address, COALESCE(v.name, '')
               FROM vm_interface_addresses a
               JOIN vm_interfaces i ON i.id = a.vm_interface_id
               LEFT JOIN vrfs v ON v.id = i.vrf_id"""
        )
        hosts += rows_to_list(await cursor.fetchall())
        interface_vrfs = {(int(r["host_id"]), interface_key(str(r["interface"]))): _vrf_of(r) for r in interfaces}
        seen_pairs = await _seen_addresses(db, days=days, interface_vrfs=interface_vrfs)
    finally:
        await db.close()
    taken = [*seen_pairs]
    for row, column in [*((r, "address") for r in interfaces), *((r, "ip_address") for r in hosts)]:
        addr = _parse_address(str(row.get(column) or "").strip().split("/")[0])
        if addr is not None:
            taken.append((_vrf_of(row), addr))
    in_use = _vrfs_by_address(taken)
    seen = _SeenIndex(seen_pairs)

    silent: dict[tuple[_Network, str], bool] = {}
    found: list[tuple[tuple[int, int], dict]] = []
    listed: dict[int, _Address] = {}
    for row in candidates:
        addr = _parse_address(row.get("address"))
        if addr is None:
            continue
        vrf = _vrf_of(row)
        if _may_be_in_vrf(vrf, in_use.get(addr, ())):
            continue
        # A row without a usable subnet is judged by the one guessed for it.
        net = _network_of(row.get("prefix_subnet")) or ipaddress.ip_network(_guess_subnet(addr))
        if (net, vrf) not in silent:
            first, last = int(net.network_address), int(net.broadcast_address)
            silent[(net, vrf)] = not seen.within(net.version, first, last, vrf)
        if silent[(net, vrf)]:
            continue
        found.append(
            (
                (addr.version, int(addr)),
                {
                    "id": row["id"],
                    "address": str(addr),
                    "subnet": str(net),
                    "vrf_name": vrf,
                    "hostname": row.get("dns_name") or "",
                    "description": row.get("description") or "",
                    "tenant_id": row.get("tenant_id"),
                    "allocated_at": utc_text(row.get("discovered_at")),
                    "last_seen": None,
                },
            )
        )
        listed[int(row["id"])] = addr
    if listed:
        # Only the listed addresses need their older sightings.
        db = await _dbcore.get_db(read_only=True)
        try:
            sightings = await _last_seen_times(db, group_ids, interface_vrfs, listed.values())
        finally:
            await db.close()
        for _key, item in found:
            times = sightings.get(listed[int(item["id"])], ())
            item["last_seen"] = max(
                (when for seen_vrf, when in times if _may_be_in_vrf(item["vrf_name"], (seen_vrf,))),
                default=None,
            )
    found.sort(key=lambda item: (item[0], item[1]["vrf_name"], item[1]["id"]))
    return {
        "allocations": [item for _key, item in found],
        "silent_subnets": sum(silent.values()),
        "current_only": list(SEEN_CURRENT_ONLY),
    }


async def get_ipam_allocation(allocation_id: int) -> dict | None:
    """One allocation with its source's ``provider`` and ``source_name``, as
    ``list_ipam_allocation_records`` returns it."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_ALLOCATION_RECORD_SELECT + " WHERE a.id = ?", (int(allocation_id),))
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def list_ipam_allocations_for_source(source_id: int) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT id, source_id, prefix_subnet, address, dns_name,
                      status, description, metadata_json, discovered_at
               FROM ipam_allocations
               WHERE source_id = ?
               ORDER BY address, id""",
            (source_id,),
        )
        return [dict(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


# ─────────────────────────────────────────────────────────────────────────────
# IPAM-driven provisioning (Phase H) – next-IP allocation w/ pending state
# ─────────────────────────────────────────────────────────────────────────────


def _serialize_pending_allocation(row: dict) -> dict:
    return {
        "id": int(row.get("id") or 0),
        "subnet": row.get("subnet") or "",
        "address": row.get("address") or "",
        "vrf_name": row.get("vrf_name") or "",
        "hostname": row.get("hostname") or "",
        "description": row.get("description") or "",
        "source_id": (int(row["source_id"]) if row.get("source_id") else None),
        "external_ref": row.get("external_ref") or "",
        "state": row.get("state") or "pending",
        "expires_at": row.get("expires_at"),
        "created_by": row.get("created_by") or "",
        "created_at": row.get("created_at"),
        "committed_at": row.get("committed_at"),
        "released_at": row.get("released_at"),
    }


def _pending_live(row: dict, now_iso: str) -> bool:
    """Whether a pending allocation (``ipam_pending_allocations`` row in
    state ``pending``) still holds its address: it has not expired.
    ``expires_at`` and ``now_iso`` are both naive UTC ISO text written by
    Python, so they compare as text."""
    expires = row.get("expires_at") or ""
    return not (expires and expires < now_iso)


def pending_allocation_expired(row: dict) -> bool:
    """Whether a next-IP hold ran out of time: still ``pending`` past its
    ``expires_at``, or released at or after it (the retention pass)."""
    if row.get("state") == "released":
        return not _pending_live(row, row.get("released_at") or "")
    return row.get("state") == "pending" and not _pending_live(row, _utc_now_iso())


async def _pending_addresses(db, net: _Network, vrf: str | None) -> set[str]:
    """The addresses of ``net`` that next-IP holds and has not committed:
    the unexpired pending allocations of the subnet in ``vrf`` (``_in_vrf``;
    ``None`` every VRF)."""
    cursor = await db.execute(
        """SELECT address, vrf_name, expires_at FROM ipam_pending_allocations
           WHERE state = 'pending' AND subnet = ?""",
        (str(net),),
    )
    now_iso = datetime.now(UTC).replace(tzinfo=None).isoformat()
    held: set[str] = set()
    for row in rows_to_list(await cursor.fetchall()):
        address = (row.get("address") or "").strip()
        if address and _in_vrf(row, vrf) and _pending_live(row, now_iso):
            held.add(address)
    return held


async def _interface_addresses_in(db, net: _Network, vrf: str | None) -> set[str]:
    """The addresses of ``net`` a device interface has (an SVI, a routed
    port: ``interface_addresses``) in ``vrf`` (``_in_vrf``; ``None`` every
    VRF), of every device, in scope or not: next-IP must not hand one out,
    whether or not a host or allocation records it."""
    cursor = await db.execute(
        "SELECT address, vrf_name FROM interface_addresses WHERE address LIKE ?",
        (_address_pattern(net),),
    )
    held: set[str] = set()
    for row in rows_to_list(await cursor.fetchall()):
        addr = _parse_address(row.get("address"), net)
        if addr is not None and _in_vrf(row, vrf):
            held.add(str(addr))
    return held


async def _dhcp_dynamic_spans(db, net: _Network, vrf: str | None) -> list[tuple[int, int]]:
    """The dynamic ranges of enabled DHCP servers, as sorted (first, last)
    address values of ``net``'s version: a server may lease any of them, so
    none is free. A scope has no VRF, as a lease has none, so a named ``vrf``
    has none. A blank or invalid range is ignored."""
    if vrf:
        return []
    cursor = await db.execute(
        """SELECT p.range_start, p.range_end FROM dhcp_scopes p
           JOIN dhcp_servers s ON s.id = p.server_id WHERE s.enabled = 1"""
    )
    spans: list[tuple[int, int]] = []
    for row in rows_to_list(await cursor.fetchall()):
        try:
            start = ipaddress.ip_address((row["range_start"] or "").strip())
            end = ipaddress.ip_address((row["range_end"] or "").strip())
        except ValueError:
            continue
        if start.version == end.version == net.version and start <= end:
            spans.append((int(start), int(end)))
    return sorted(spans)


def _hosts_outside(net: _Network, spans: list[tuple[int, int]]) -> Iterator[_Address]:
    """``net.hosts()`` without the addresses of ``spans`` (sorted), stepping
    over each span whole: an IPv6 range is too long to walk."""
    value, last = int(net.network_address), int(net.broadcast_address)
    if net.num_addresses > 2:
        value += 1
        if net.version == 4:
            last -= 1
    address = type(net.network_address)
    for start, end in [*spans, (last + 1, last + 1)]:
        while value < start and value <= last:
            yield address(value)
            value += 1
        value = max(value, end + 1)


def _reserved_spans(net: _Network, rows: Iterable[dict]) -> list[tuple[int, int]]:
    """The reserved ranges of ``rows`` (``ipam_reservations``) as sorted
    (first, last) address values of ``net``'s version. A range is never
    enumerated: it can hold a whole IPv6 /64. An invalid one is ignored."""
    spans: list[tuple[int, int]] = []
    for row in rows:
        try:
            start = ipaddress.ip_address(row["start_ip"])
            end = ipaddress.ip_address(row["end_ip"])
        except ValueError:
            continue
        if start.version == end.version == net.version and start <= end:
            spans.append((int(start), int(end)))
    return sorted(spans)


def _merge_spans(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """``spans`` (sorted by first value) with overlapping and adjoining
    ranges joined, so each address counts once; an empty one is dropped."""
    merged: list[tuple[int, int]] = []
    for lo, hi in spans:
        if lo > hi:
            continue
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


async def _occupied_ips_for_subnet(db, subnet: str, vrf_name: str) -> set[str]:
    """Return the set of single IPs already taken in this subnet+vrf.

    Combines:
      - inventory hosts (filtered to subnet, matching vrf if non-empty)
      - external/local IPAM allocations under this prefix (matching vrf when set)
      - active pending allocations that have not expired
      - device interface addresses (``_interface_addresses_in``)
      - addresses seen live on the network (``SEEN_WINDOW_DAYS``: an ARP or
        NDP row of the vrf when it is set, a DHCP lease, a Meraki client or
        a cloud resource for the global table), so next-IP never hands out
        an address a device answers on

    Reserved ranges are not in the set: ``_reserved_spans`` has them as
    ranges.

    A row's VRF is ``_vrf_of``'s, as for the subnet detail. With no
    ``vrf_name`` every VRF's rows take an address; an allocation with no
    VRF takes it in every VRF.
    """
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return set()
    only = vrf_name or None
    # Read before the allocations: a commit saves the allocation, then closes
    # its hold, so a hold committed during these reads is seen in one of them.
    occupied = await _pending_addresses(db, net, only)

    cursor = await db.execute(
        "SELECT ip_address, vrf_name FROM hosts WHERE ip_address != '' AND ip_address IS NOT NULL"
    )
    for row in rows_to_list(await cursor.fetchall()):
        ip_s = (row["ip_address"] or "").strip().split("/")[0]
        if not _in_vrf(row, only):
            continue
        try:
            if ipaddress.ip_address(ip_s) in net:
                occupied.add(ip_s)
        except ValueError:
            continue

    cursor = await db.execute(
        "SELECT address, vrf_name FROM ipam_allocations WHERE prefix_subnet = ?",
        (str(net),),
    )
    for row in rows_to_list(await cursor.fetchall()):
        if _vrf_of(row) and not _in_vrf(row, only):
            continue
        ip_s = (row.get("address") or "").strip()
        if ip_s:
            occupied.add(ip_s)

    occupied |= await _interface_addresses_in(db, net, only)

    # A lease, a Meraki client or a cloud resource has no VRF (""), so it
    # takes an address of the global table only: the rule of
    # ``_seen_filters``, as the subnet detail reads them.
    for _seen_vrf, addr in await _seen_addresses(db, network=net, vrf=only):
        occupied.add(str(addr))

    return occupied


# First key of the Postgres advisory lock next-IP holds on a subnet and VRF;
# the second is their hash.
_NEXT_IP_PG_LOCK_SPACE = 0x49504E58  # "IPNX"


async def allocate_next_ip(
    *,
    subnet: str,
    vrf_name: str = "",
    hostname: str = "",
    description: str = "",
    source_id: int | None = None,
    ttl_seconds: int = 900,
    created_by: str = "",
) -> dict:
    """Reserve the first available IP in `subnet` and persist a pending row.

    Requests for one subnet and VRF take turns, across app processes: each
    sees the addresses the earlier ones hold.

    An address in a DHCP dynamic range (``_dhcp_dynamic_spans``) is never
    handed out.

    Raises ValueError on bad subnet or when no addresses are available.
    Returns a serialized pending-allocation dict including `address` and `id`.
    """
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError as exc:
        raise ValueError(f"Invalid subnet: {subnet}") from exc

    vrf_name = (vrf_name or "").strip()
    ttl = max(60, min(86400, int(ttl_seconds or 900)))
    expires_at = (datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=ttl)).isoformat()

    db = await _dbcore.get_db()
    try:
        # Held until the commit below, or the rollback when the section is
        # released, so the next request reads this one's pending row.
        async with db.atomic():
            await db.execute(
                "SELECT pg_advisory_xact_lock(?, hashtext(?))", (_NEXT_IP_PG_LOCK_SPACE, f"{net} {vrf_name}")
            )
        occupied = await _occupied_ips_for_subnet(db, str(net), vrf_name)

        cursor = await db.execute(
            "SELECT start_ip, end_ip FROM ipam_reservations WHERE subnet = ?",
            (str(net),),
        )
        reserved = _reserved_spans(net, rows_to_list(await cursor.fetchall()))
        dynamic = await _dhcp_dynamic_spans(db, net, vrf_name)
        taken = sorted(reserved + dynamic)
        chosen = next((str(a) for a in _hosts_outside(net, taken) if str(a) not in occupied), None)

        if chosen is None:
            reason = f"No available addresses in {net}"
            if dynamic and any(str(a) not in occupied for a in _hosts_outside(net, reserved)):
                reason += ": the only free ones are in a DHCP server's dynamic range"
            raise ValueError(reason)

        cursor = await db.execute(
            """INSERT INTO ipam_pending_allocations
                  (subnet, address, vrf_name, hostname, description,
                   source_id, state, expires_at, created_by)
               VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (
                str(net),
                chosen,
                vrf_name,
                hostname or "",
                description or "",
                int(source_id) if source_id else None,
                expires_at,
                created_by or "",
            ),
        )
        await db.commit()
        pid = cursor.lastrowid
        cur2 = await db.execute("SELECT * FROM ipam_pending_allocations WHERE id = ?", (pid,))
        row = await cur2.fetchone()
        return (
            _serialize_pending_allocation(dict(row))
            if row
            else {
                "id": pid,
                "address": chosen,
                "subnet": str(net),
                "vrf_name": vrf_name,
                "state": "pending",
                "expires_at": expires_at,
            }
        )
    finally:
        await db.close()


async def get_pending_allocation(allocation_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute("SELECT * FROM ipam_pending_allocations WHERE id = ?", (int(allocation_id),))
        row = await cur.fetchone()
        return _serialize_pending_allocation(dict(row)) if row else None
    finally:
        await db.close()


async def list_pending_allocations(
    state: str | None = None,
    include_expired: bool = False,
    limit: int = 200,
    *,
    subnets: Iterable[str] | None = None,
    subnet: str | None = None,
    vrf: str | None = None,
) -> list[dict]:
    """``subnets`` (object scope; ``None``: every row) keeps the rows of
    those subnets; ``subnet`` (canonical CIDR) and ``vrf`` ("" the global
    table) keep one subnet's or VRF's. All apply before ``limit``."""
    clauses: list[str] = []
    params: list = []
    if subnets is not None:
        wanted = sorted(set(subnets))
        if not wanted:
            return []
        clauses.append(f"subnet IN ({','.join('?' * len(wanted))})")
        params.extend(wanted)
    if subnet is not None:
        clauses.append("subnet = ?")
        params.append(subnet)
    if vrf is not None:
        clauses.append("TRIM(vrf_name) = ?")
        params.append(vrf.strip())
    db = await _dbcore.get_db()
    try:
        if state:
            clauses.append("state = ?")
            params.append(state)
        if state == "pending" and not include_expired:
            clauses.append("expires_at >= ?")
            params.append(datetime.now(UTC).replace(tzinfo=None).isoformat())
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(int(limit))
        cur = await db.execute(
            f"SELECT * FROM ipam_pending_allocations{where} ORDER BY created_at DESC LIMIT ?",
            tuple(params),
        )
        rows = rows_to_list(await cur.fetchall())
        return [_serialize_pending_allocation(r) for r in rows]
    finally:
        await db.close()


async def update_pending_allocation_state(
    allocation_id: int,
    *,
    state: str,
    external_ref: str | None = None,
    source_id: int | None = None,
) -> dict | None:
    """Mark a pending allocation as committed or released."""
    if state not in ("committed", "released"):
        raise ValueError("state must be 'committed' or 'released'")
    ts_col = "committed_at" if state == "committed" else "released_at"
    db = await _dbcore.get_db()
    try:
        sets: list[str] = ["state = ?", f"{ts_col} = ?"]
        params: list = [state, datetime.now(UTC).replace(tzinfo=None).isoformat()]
        if external_ref is not None:
            sets.append("external_ref = ?")
            params.append(external_ref)
        if source_id is not None:
            sets.append("source_id = ?")
            params.append(int(source_id))
        params.append(int(allocation_id))
        await db.execute(
            f"UPDATE ipam_pending_allocations SET {', '.join(sets)} WHERE id = ?",
            tuple(params),
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM ipam_pending_allocations WHERE id = ?", (int(allocation_id),))
        row = await cur.fetchone()
        return _serialize_pending_allocation(dict(row)) if row else None
    finally:
        await db.close()


async def expire_stale_pending_allocations() -> int:
    """Mark expired pending rows as released. Returns number of rows updated."""
    db = await _dbcore.get_db()
    try:
        now_iso = datetime.now(UTC).replace(tzinfo=None).isoformat()
        cur = await db.execute(
            """UPDATE ipam_pending_allocations
               SET state = 'released', released_at = ?
               WHERE state = 'pending' AND expires_at < ?""",
            (now_iso, now_iso),
        )
        await db.commit()
        return int(cur.rowcount or 0)
    finally:
        await db.close()


# ─────────────────────────────────────────────────────────────────────────────
# Historical IP allocation tracking (Phase I)
# ─────────────────────────────────────────────────────────────────────────────


def _history_address(address: str) -> str | None:
    """``address`` as the history keeps it: the canonical text of the IP
    address, so every spelling finds one history (``2001:0DB8:0:0::1`` is
    ``2001:db8::1``; an interface such as ``192.0.2.1/24`` gives its
    address). ``None`` for text that is no address. Migration 0180 rewrote
    the rows stored before."""
    text = (address or "").strip()
    try:
        return str(ipaddress.ip_interface(text).ip if "/" in text else ipaddress.ip_address(text))
    except ValueError:
        return None


def _serialize_ip_history(row: dict) -> dict:
    return {
        "id": int(row.get("id") or 0),
        "address": row.get("address") or "",
        "vrf_name": row.get("vrf_name") or "",
        "hostname": row.get("hostname") or "",
        "source_type": row.get("source_type") or "",
        "source_ref": row.get("source_ref") or "",
        "started_at": row.get("started_at"),
        "ended_at": row.get("ended_at"),
        "recorded_by": row.get("recorded_by") or "",
        "note": row.get("note") or "",
    }


def _serialize_subnet_utilization(row: dict) -> dict:
    return {
        "id": int(row.get("id") or 0),
        "subnet": row.get("subnet") or "",
        "vrf_name": row.get("vrf_name") or "",
        "total": int(row.get("total") or 0),
        "used": int(row.get("used") or 0),
        "reserved": int(row.get("reserved") or 0),
        "pending": int(row.get("pending") or 0),
        "free": int(row.get("free") or 0),
        "utilization_pct": float(row.get("utilization_pct") or 0.0),
        # The in-use share of the usable addresses (``used`` / ``total``),
        # as the subnet list shows it: what the fill alerts and the
        # forecast of one subnet follow. ``utilization_pct`` also counts
        # the reserved and pending addresses.
        "in_use_pct": in_use_pct(row.get("used"), row.get("total")),
        "captured_at": row.get("captured_at"),
    }


async def record_ip_assignment(
    *,
    address: str,
    hostname: str = "",
    vrf_name: str = "",
    source_type: str = "",
    source_ref: str = "",
    recorded_by: str = "",
    note: str = "",
) -> dict | None:
    """Record that `address` (in optional VRF) is now assigned to `hostname`.

    Closes any existing open history row for the same (address, vrf) before
    inserting the new open row, so the timeline stays consistent. No-op if
    the address is already open with the same hostname/source. The address
    is stored in its canonical form (``_history_address``).
    """
    canonical = _history_address(address)
    if canonical is None:
        return None
    address = canonical
    vrf_name = (vrf_name or "").strip()
    now_iso = datetime.now(UTC).replace(tzinfo=None).isoformat()

    db = await _dbcore.get_db()
    try:
        cur = await db.execute(
            """SELECT id, hostname, source_type, source_ref FROM ipam_ip_history
               WHERE address = ? AND vrf_name = ? AND ended_at IS NULL
               ORDER BY started_at DESC LIMIT 1""",
            (address, vrf_name),
        )
        existing = await cur.fetchone()
        if existing:
            existing_d = dict(existing)
            if (
                (existing_d.get("hostname") or "") == hostname
                and (existing_d.get("source_type") or "") == source_type
                and (existing_d.get("source_ref") or "") == source_ref
            ):
                cur2 = await db.execute("SELECT * FROM ipam_ip_history WHERE id = ?", (existing_d["id"],))
                row = await cur2.fetchone()
                return _serialize_ip_history(dict(row)) if row else None
            await db.execute(
                "UPDATE ipam_ip_history SET ended_at = ? WHERE id = ?",
                (now_iso, existing_d["id"]),
            )

        cur3 = await db.execute(
            """INSERT INTO ipam_ip_history
                  (address, vrf_name, hostname, source_type, source_ref,
                   started_at, recorded_by, note)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                address,
                vrf_name,
                hostname or "",
                source_type or "",
                source_ref or "",
                now_iso,
                recorded_by or "",
                note or "",
            ),
        )
        await db.commit()
        new_id = cur3.lastrowid
        cur4 = await db.execute("SELECT * FROM ipam_ip_history WHERE id = ?", (new_id,))
        row = await cur4.fetchone()
        return _serialize_ip_history(dict(row)) if row else None
    finally:
        await db.close()


async def record_ip_release(
    *,
    address: str,
    vrf_name: str = "",
    recorded_by: str = "",
    note: str = "",
) -> int:
    """Close the open history row for (address, vrf), whatever spelling of
    the address is given. Returns rows updated."""
    address = _history_address(address) or (address or "").strip()
    if not address:
        return 0
    vrf_name = (vrf_name or "").strip()
    now_iso = datetime.now(UTC).replace(tzinfo=None).isoformat()
    db = await _dbcore.get_db()
    try:
        cur = await db.execute(
            """UPDATE ipam_ip_history
               SET ended_at = ?,
                   note = CASE WHEN ? = '' THEN note ELSE ? END
               WHERE address = ? AND vrf_name = ? AND ended_at IS NULL""",
            (now_iso, note or "", note or "", address, vrf_name),
        )
        # recorded_by is intentionally not stored on release - it's an event,
        # not a new assignment. Caller can pass via note if needed.
        _ = recorded_by
        await db.commit()
        return int(cur.rowcount or 0)
    finally:
        await db.close()


async def get_ip_history(
    address: str,
    vrf_name: str = "",
    limit: int = 100,
) -> list[dict]:
    """Return assignment history for an IP (any spelling), newest first."""
    address = _history_address(address) or (address or "").strip()
    if not address:
        return []
    vrf_name = (vrf_name or "").strip()
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute(
            """SELECT * FROM ipam_ip_history
               WHERE address = ? AND vrf_name = ?
               ORDER BY started_at DESC LIMIT ?""",
            (address, vrf_name, int(limit)),
        )
        rows = rows_to_list(await cur.fetchall())
        return [_serialize_ip_history(r) for r in rows]
    finally:
        await db.close()


async def find_ip_owner_at(
    address: str,
    when: datetime,
    vrf_name: str = "",
) -> dict | None:
    """Who held `address` (any spelling) at `when` (no zone: UTC)? Returns
    the matching history row or None. The stored times are compared as
    times (``_time_compare``), so every form of them and of `when` agrees."""
    address = _history_address(address) or (address or "").strip()
    if not address:
        return None
    vrf_name = (vrf_name or "").strip()
    started, started_args = _time_compare("started_at", "<=", when)
    ended, ended_args = _time_compare("ended_at", ">=", when)
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute(
            "SELECT * FROM ipam_ip_history WHERE address = ? AND vrf_name = ?"
            f" AND {started} AND (ended_at IS NULL OR {ended})"
            " ORDER BY started_at DESC LIMIT 1",  # nosec B608 - fixed column names, placeholders only
            (address, vrf_name, *started_args, *ended_args),
        )
        row = await cur.fetchone()
        return _serialize_ip_history(dict(row)) if row else None
    finally:
        await db.close()


async def list_ip_history_for_hostname(hostname: str, limit: int = 200) -> list[dict]:
    """All IPs ever assigned to `hostname`, newest first."""
    hostname = (hostname or "").strip()
    if not hostname:
        return []
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute(
            """SELECT * FROM ipam_ip_history
               WHERE hostname = ?
               ORDER BY started_at DESC LIMIT ?""",
            (hostname, int(limit)),
        )
        rows = rows_to_list(await cur.fetchall())
        return [_serialize_ip_history(r) for r in rows]
    finally:
        await db.close()


def _host_index(rows: Iterable[dict]) -> _SeenIndex:
    """The addresses of inventory hosts (``hosts`` rows: ``ip_address``,
    ``vrf_name``) by VRF."""
    pairs: list[tuple[str, _Address]] = []
    for row in rows:
        addr = _parse_address(str(row.get("ip_address") or "").strip().split("/")[0])
        if addr is not None:
            pairs.append((str(row.get("vrf_name") or "").strip(), addr))
    return _SeenIndex(pairs)


def _rows_by(rows: Iterable[dict], column: str) -> dict[str, list[dict]]:
    """``rows`` grouped by the text of ``column``, as a query ``WHERE
    column = ?`` would select them."""
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(str(row.get(column) or ""), []).append(row)
    return grouped


# The largest signed 64-bit integer: a /64's address count overflows the
# columns, so the stored counts are clamped (the percent keeps the true count).
_INT64_MAX = 9223372036854775807

_UTILIZATION_INSERT = """INSERT INTO ipam_subnet_utilization
       (subnet, vrf_name, total, used, reserved, pending, free, utilization_pct)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)"""


def _utilization_counts(
    net: _Network,
    vrf_name: str,
    *,
    hosts: _SeenIndex,
    seen: _SeenIndex,
    allocations: Iterable[dict],
    reservations: Iterable[dict],
    pending_rows: Iterable[dict],
    now_iso: str,
) -> tuple[int, int, int, int, int, float]:
    """What a snapshot of ``net`` in ``vrf_name`` stores: ``(total, used,
    reserved, pending, free, utilization_pct)``, from the rows of the
    subnet (one subnet's snapshot and the snapshot of every subnet count
    alike).

    ``used``: the inventory host addresses (``hosts``, of the VRF; no VRF:
    of any), the allocations of the prefix (``ipam_allocations`` rows whose
    ``prefix_subnet`` is the subnet; one of another VRF is left out) and
    the addresses seen live (``seen``, as the hosts), each once.
    ``reserved``: the addresses of the subnet's reserved ranges
    (``ipam_reservations`` rows) not in use. ``pending``: the unexpired
    pending allocations of the subnet (``ipam_pending_allocations`` rows, of
    the VRF) neither in use nor reserved. ``utilization_pct`` is the share
    of the usable addresses those three take, ``free`` the rest."""
    usable_first, usable_last, total = usable_span(net)

    def usable_int(text: str) -> int | None:
        """The integer of ``text`` when it is a usable address of ``net``."""
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            return None
        if ip.version != net.version:
            return None
        value = int(ip)
        return value if usable_first <= value <= usable_last else None

    vrf_only = vrf_name or None
    used_ints: set[int] = set(hosts.within(net.version, usable_first, usable_last, vrf_only))
    for row in allocations:
        a_vrf = (row.get("vrf_name") or "").strip()
        if vrf_name and a_vrf and a_vrf != vrf_name:
            continue
        value = usable_int((row.get("address") or "").strip())
        if value is not None:
            used_ints.add(value)
    used_ints.update(seen.within(net.version, usable_first, usable_last, vrf_only))

    # Reserved ranges as merged integer intervals clamped to the usable
    # space: a range is never enumerated.
    merged = _merge_spans(
        (max(start, usable_first), min(end, usable_last)) for start, end in _reserved_spans(net, reservations)
    )
    # An address in use is not counted again as reserved.
    reserved_total = sum(hi - lo + 1 for lo, hi in merged)
    reserved = max(0, reserved_total - sum(1 for v in used_ints if _in_spans(v, merged)))

    counted_pending: set[int] = set()
    for row in pending_rows:
        p_vrf = (row.get("vrf_name") or "").strip()
        if vrf_name and p_vrf != vrf_name:
            continue
        if not _pending_live(row, now_iso):
            continue
        value = usable_int((row.get("address") or "").strip())
        if value is None or value in used_ints or _in_spans(value, merged):
            continue
        counted_pending.add(value)
    pending = len(counted_pending)

    used = len(used_ints)
    consumed = used + reserved + pending
    free = max(0, total - consumed)
    pct = (consumed / total * 100.0) if total > 0 else 0.0
    # ``used`` and ``pending`` count rows, so only the span counts can overflow.
    return min(total, _INT64_MAX), used, min(reserved, _INT64_MAX), pending, min(free, _INT64_MAX), pct


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


async def snapshot_subnet_utilization(
    subnet: str, vrf_name: str = "", *, seen: _SeenIndex | None = None
) -> dict | None:
    """Compute utilization for a subnet+vrf and persist a time-series row
    (the counts of ``_utilization_counts``).

    ``seen`` is the seen addresses read once for many snapshots (``None``:
    read this subnet's). Every subnet at once:
    ``capture_subnet_utilization``."""
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return None
    vrf_name = (vrf_name or "").strip()
    sn = str(net)

    db = await _dbcore.get_db()
    try:
        cur = await db.execute(
            "SELECT ip_address, vrf_name FROM hosts WHERE ip_address != '' AND ip_address IS NOT NULL"
        )
        hosts = _host_index(rows_to_list(await cur.fetchall()))
        cur = await db.execute(
            "SELECT address, vrf_name FROM ipam_allocations WHERE prefix_subnet = ?",
            (sn,),
        )
        allocations = rows_to_list(await cur.fetchall())
        # Seen addresses, of the subnet's VRF as for the hosts (no VRF: any).
        if seen is None:
            seen = _SeenIndex(await _seen_addresses(db, network=net))
        cur = await db.execute(
            "SELECT start_ip, end_ip FROM ipam_reservations WHERE subnet = ?",
            (sn,),
        )
        reservations = rows_to_list(await cur.fetchall())
        cur = await db.execute(
            """SELECT address, vrf_name, expires_at FROM ipam_pending_allocations
               WHERE state = 'pending' AND subnet = ?""",
            (sn,),
        )
        pending_rows = rows_to_list(await cur.fetchall())
        counts = _utilization_counts(
            net,
            vrf_name,
            hosts=hosts,
            seen=seen,
            allocations=allocations,
            reservations=reservations,
            pending_rows=pending_rows,
            now_iso=_utc_now_iso(),
        )
        cur = await db.execute(_UTILIZATION_INSERT, (sn, vrf_name, *counts))
        await db.commit()
        new_id = cur.lastrowid
        cur2 = await db.execute("SELECT * FROM ipam_subnet_utilization WHERE id = ?", (new_id,))
        row = await cur2.fetchone()
        return _serialize_subnet_utilization(dict(row)) if row else None
    finally:
        await db.close()


def _snapshot_pairs(known: Iterable[dict], host_rows: Iterable[dict]) -> list[tuple[str, str, bool]]:
    """Each ``(subnet, vrf, inferred)`` to snapshot, sorted: every subnet
    of ``known`` (``list_ipam_known_subnets`` rows) once per VRF, then the
    /24 (IPv6: /64) guessed for each inventory host that no known subnet
    of its VRF holds (``inferred``), as the overview lists those."""
    pairs: dict[tuple[str, str], bool] = {}
    by_vrf: dict[str, list[tuple[_Network, tuple[str, str]]]] = {}
    for row in known:
        key = (str(row["subnet"]), str(row.get("vrf") or ""))
        if key in pairs:
            continue
        try:
            net = ipaddress.ip_network(key[0], strict=False)
        except ValueError:
            continue
        pairs[key] = False
        by_vrf.setdefault(key[1], []).append((net, key))
    holding = {vrf: PrefixIndex(entries) for vrf, entries in by_vrf.items()}
    for row in host_rows:
        addr = _parse_address(str(row.get("ip_address") or "").strip().split("/")[0])
        if addr is None:
            continue
        vrf = str(row.get("vrf_name") or "").strip()
        if vrf in holding and holding[vrf].match(addr) is not None:
            continue
        pairs.setdefault((_guess_subnet(addr), vrf), True)
    return [(subnet, vrf, inferred) for (subnet, vrf), inferred in sorted(pairs.items())]


async def capture_subnet_utilization(topology_subnets: list[dict] | None = None) -> list[dict]:
    """Snapshot every subnet IPAM knows, in one pass; returns the rows
    stored (``subnet``, ``vrf_name``, ``total``, ``used``, ``reserved``,
    ``pending``, ``free``, ``utilization_pct``, ``inferred``).

    The subnets are those of ``_snapshot_pairs``: ``list_ipam_known_subnets``
    (``topology_subnets`` as there) and the guessed subnets of the hosts
    that none holds. Each table is read once for every subnet and the rows
    are inserted in one batch, so the number of statements does not grow
    with the subnets; each subnet's counts are those
    ``snapshot_subnet_utilization`` stores for it."""
    known = await list_ipam_known_subnets(topology_subnets)
    db = await _dbcore.get_db()
    try:
        cur = await db.execute(
            "SELECT ip_address, vrf_name FROM hosts WHERE ip_address != '' AND ip_address IS NOT NULL"
        )
        host_rows = rows_to_list(await cur.fetchall())
        cur = await db.execute("SELECT prefix_subnet, address, vrf_name FROM ipam_allocations")
        allocations = _rows_by(rows_to_list(await cur.fetchall()), "prefix_subnet")
        cur = await db.execute("SELECT subnet, start_ip, end_ip FROM ipam_reservations")
        reservations = _rows_by(rows_to_list(await cur.fetchall()), "subnet")
        cur = await db.execute(
            "SELECT subnet, address, vrf_name, expires_at FROM ipam_pending_allocations WHERE state = 'pending'"
        )
        pending = _rows_by(rows_to_list(await cur.fetchall()), "subnet")
        seen = _SeenIndex(await _seen_addresses(db))
        hosts = _host_index(host_rows)
        now_iso = _utc_now_iso()
        stored: list[dict] = []
        values: list[tuple] = []
        for subnet, vrf, inferred in _snapshot_pairs(known, host_rows):
            net = ipaddress.ip_network(subnet, strict=False)
            counts = _utilization_counts(
                net,
                vrf,
                hosts=hosts,
                seen=seen,
                allocations=allocations.get(subnet, ()),
                reservations=reservations.get(subnet, ()),
                pending_rows=pending.get(subnet, ()),
                now_iso=now_iso,
            )
            values.append((subnet, vrf, *counts))
            total, used, reserved, pending_count, free, pct = counts
            stored.append(
                {
                    "subnet": subnet,
                    "vrf_name": vrf,
                    "total": total,
                    "used": used,
                    "reserved": reserved,
                    "pending": pending_count,
                    "free": free,
                    "utilization_pct": pct,
                    "inferred": inferred,
                }
            )
        if values:
            await db.executemany(_UTILIZATION_INSERT, values)
            await db.commit()
        return stored
    finally:
        await db.close()


async def snapshot_all_subnet_utilization(topology_subnets: list[dict] | None = None) -> int:
    """Snapshot every subnet IPAM knows (``capture_subnet_utilization``).
    Returns the number of snapshot rows written."""
    return len(await capture_subnet_utilization(topology_subnets))


async def list_subnet_utilization(
    subnet: str | None = None,
    vrf_name: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 500,
    *,
    subnets: Iterable[str] | None = None,
) -> list[dict]:
    """Return time-series utilization rows, newest first, captured from
    ``since`` to ``until`` (both kept; no zone: UTC). ``subnets`` (object
    scope; ``None``: every row) keeps the rows of those subnets."""
    clauses: list[str] = []
    params: list = []
    if subnets is not None:
        wanted = sorted(set(subnets))
        if not wanted:
            return []
        clauses.append(f"subnet IN ({','.join('?' * len(wanted))})")
        params.extend(wanted)
    if subnet:
        clauses.append("subnet = ?")
        params.append(subnet)
    if vrf_name is not None:
        clauses.append("vrf_name = ?")
        params.append(vrf_name)
    for op, moment in ((">=", since), ("<=", until)):
        if moment is not None:
            clause, args = _time_compare("captured_at", op, moment)
            clauses.append(clause)
            params.extend(args)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(int(limit))
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute(
            f"SELECT * FROM ipam_subnet_utilization{where} ORDER BY captured_at DESC LIMIT ?",
            tuple(params),
        )
        rows = rows_to_list(await cur.fetchall())
        return [_serialize_subnet_utilization(r) for r in rows]
    finally:
        await db.close()


async def prune_ip_history(retention_days: int = 365) -> int:
    """Delete closed history rows older than retention_days. Returns rows removed."""
    if retention_days <= 0:
        return 0
    older, args = _time_compare("ended_at", "<", _days_ago(retention_days))
    return await _dbcore.chunked_delete("ipam_ip_history", f"ended_at IS NOT NULL AND {older}", args)


async def prune_subnet_utilization(retention_days: int = 365) -> int:
    """Delete utilization snapshots older than retention_days."""
    if retention_days <= 0:
        return 0
    older, args = _time_compare("captured_at", "<", _days_ago(retention_days))
    return await _dbcore.chunked_delete("ipam_subnet_utilization", older, args)


def _days_ago(days: int) -> datetime:
    """The moment ``days`` days ago (UTC): the start of a window or a
    retention cutoff, compared with a stored time by ``_time_compare``."""
    return datetime.now(UTC) - timedelta(days=int(days))


async def list_subnet_utilization_points(
    lookback_days: int, *, subnet: str | None = None, vrf_name: str | None = None
) -> list[dict]:
    """The snapshots of the last ``lookback_days`` days (of one subnet and
    VRF when given), by subnet and VRF, oldest first: ``subnet``,
    ``vrf_name``, ``captured_at``, ``used``, ``total`` (the points of a
    forecast, ``netcontrol.ipam_forecast``)."""
    window, window_args = _time_compare("captured_at", ">=", _days_ago(lookback_days))
    clauses = [window]
    params: list = [*window_args]
    if subnet is not None:
        clauses.append("subnet = ?")
        params.append(subnet)
    if vrf_name is not None:
        clauses.append("vrf_name = ?")
        params.append(vrf_name)
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute(
            "SELECT subnet, vrf_name, captured_at, used, total FROM ipam_subnet_utilization WHERE "
            + " AND ".join(clauses)
            + " ORDER BY subnet, vrf_name, captured_at",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return rows_to_list(await cur.fetchall())
    finally:
        await db.close()


async def list_subnet_gateways() -> dict[tuple[str, str], dict]:
    """By ``(subnet, VRF)``, the inventory device with an interface address
    in the subnet (``interface_addresses``, as the overview's gateways; a
    /32 or /128 is no subnet), the one with the lowest host id when several
    are: ``{"id", "hostname", "group_id"}`` (of the ``hosts`` row)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute(
            """SELECT a.network, a.vrf_name, h.id AS host_id, h.hostname, h.group_id
               FROM interface_addresses a JOIN hosts h ON h.id = a.host_id
               WHERE a.network != '' ORDER BY h.id"""
        )
        rows = rows_to_list(await cur.fetchall())
    finally:
        await db.close()
    gateways: dict[tuple[str, str], dict] = {}
    for row in rows:
        try:
            net = ipaddress.ip_network(str(row.get("network") or "").strip(), strict=False)
        except ValueError:
            continue
        if net.prefixlen == net.max_prefixlen:
            continue
        gateways.setdefault(
            (str(net), str(row.get("vrf_name") or "").strip()),
            {"id": int(row["host_id"]), "hostname": row.get("hostname") or "", "group_id": row.get("group_id")},
        )
    return gateways


def _serialize_subnet_alert(row: dict) -> dict:
    days = row.get("days_to_target")
    return {
        "subnet": row.get("subnet") or "",
        "vrf_name": row.get("vrf_name") or "",
        "level": row.get("level") or "",
        "reason": row.get("reason") or "",
        "in_use_pct": float(row.get("in_use_pct") or 0.0),
        "days_to_target": float(days) if days is not None else None,
        "raised_at": row.get("raised_at"),
        "updated_at": row.get("updated_at"),
    }


async def list_ipam_subnet_alerts(subnet: str | None = None, vrf_name: str | None = None) -> list[dict]:
    """The subnets in a fill alert (``ipam_subnet_alerts``; of one subnet
    and VRF when given), by subnet: ``subnet``, ``vrf_name``, ``level``
    (``warning``, ``critical``), ``reason`` (``threshold``, ``forecast``),
    ``in_use_pct``, ``days_to_target``, ``raised_at``, ``updated_at``."""
    clauses: list[str] = []
    params: list = []
    if subnet is not None:
        clauses.append("subnet = ?")
        params.append(subnet)
    if vrf_name is not None:
        clauses.append("vrf_name = ?")
        params.append(vrf_name)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cur = await db.execute(
            f"SELECT * FROM ipam_subnet_alerts{where} ORDER BY subnet, vrf_name",  # nosec B608 - fixed clauses, placeholders only
            tuple(params),
        )
        return [_serialize_subnet_alert(r) for r in rows_to_list(await cur.fetchall())]
    finally:
        await db.close()


async def save_ipam_subnet_alerts(levels: Iterable[dict], cleared: Iterable[tuple[str, str]] = ()) -> None:
    """Store the level of each subnet in a fill alert (``levels`` rows:
    ``subnet``, ``vrf_name``, ``level``, ``reason``, ``in_use_pct``,
    ``days_to_target``; one already stored keeps its ``raised_at``) and
    forget the ``(subnet, vrf)`` of ``cleared``. One statement each."""
    upserts = [
        (
            r["subnet"],
            r["vrf_name"],
            r["level"],
            r.get("reason") or "",
            float(r.get("in_use_pct") or 0.0),
            r.get("days_to_target"),
        )
        for r in levels
    ]
    removed = [(subnet, vrf) for subnet, vrf in cleared]
    if not upserts and not removed:
        return
    db = await _dbcore.get_db()
    try:
        if upserts:
            await db.executemany(
                """INSERT INTO ipam_subnet_alerts
                       (subnet, vrf_name, level, reason, in_use_pct, days_to_target, raised_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                   ON CONFLICT (subnet, vrf_name) DO UPDATE SET
                       level = excluded.level, reason = excluded.reason, in_use_pct = excluded.in_use_pct,
                       days_to_target = excluded.days_to_target, updated_at = excluded.updated_at""",
                upserts,
            )
        if removed:
            await db.executemany("DELETE FROM ipam_subnet_alerts WHERE subnet = ? AND vrf_name = ?", removed)
        await db.commit()
    finally:
        await db.close()


# ─────────────────────────────────────────────────────────────────────────────
# IPAM Reporting (Phase J)
# ─────────────────────────────────────────────────────────────────────────────


async def generate_ipam_utilization_report_data(
    vrf_name: str | None = None,
    threshold_pct: float = 0.0,
) -> list[dict]:
    """Latest utilization snapshot per (subnet, vrf), filtered by threshold.

    Returns one row per known (subnet, vrf), using the most recent snapshot.
    Falls back to a live snapshot computation for subnets that have never been
    captured. Sorted by utilization_pct descending so capacity-planning
    audiences see the most-stressed subnets first.
    """
    pairs: set[tuple[str, str]] = set()
    db = await _dbcore.get_db()
    try:
        cur = await db.execute(
            "SELECT DISTINCT subnet, vrf FROM ipam_prefixes WHERE subnet IS NOT NULL AND subnet != ''"
        )
        for row in rows_to_list(await cur.fetchall()):
            sn = (row.get("subnet") or "").strip()
            v = (row.get("vrf") or "").strip()
            if sn and (vrf_name is None or v == vrf_name):
                pairs.add((sn, v))
        cur = await db.execute("SELECT DISTINCT subnet, vrf_name FROM ipam_subnet_utilization")
        for row in rows_to_list(await cur.fetchall()):
            sn = (row.get("subnet") or "").strip()
            v = (row.get("vrf_name") or "").strip()
            if sn and (vrf_name is None or v == vrf_name):
                pairs.add((sn, v))
        cur = await db.execute(
            "SELECT ip_address, vrf_name FROM hosts WHERE ip_address IS NOT NULL AND ip_address != ''"
        )
        for row in rows_to_list(await cur.fetchall()):
            ip_s = (row.get("ip_address") or "").strip().split("/")[0]
            v = (row.get("vrf_name") or "").strip()
            if vrf_name is not None and v != vrf_name:
                continue
            sn = _infer_subnet(ip_s)
            if sn:
                pairs.add((sn, v))
    finally:
        await db.close()

    rows: list[dict] = []
    for subnet, vrf in pairs:
        snap = None
        existing = await list_subnet_utilization(subnet=subnet, vrf_name=vrf, limit=1)
        if existing:
            snap = existing[0]
        else:
            snap = await snapshot_subnet_utilization(subnet, vrf)
        if not snap:
            continue
        pct = float(snap.get("utilization_pct") or 0.0)
        if pct < float(threshold_pct):
            continue
        rows.append(
            {
                "subnet": snap.get("subnet"),
                "vrf_name": snap.get("vrf_name") or "",
                "total": int(snap.get("total") or 0),
                "used": int(snap.get("used") or 0),
                "reserved": int(snap.get("reserved") or 0),
                "pending": int(snap.get("pending") or 0),
                "free": int(snap.get("free") or 0),
                "utilization_pct": round(pct, 2),
                "captured_at": snap.get("captured_at"),
            }
        )
    rows.sort(key=lambda r: (-r["utilization_pct"], r["subnet"]))
    return rows


async def generate_ipam_forecast_report_data(
    vrf_name: str | None = None,
    lookback_days: int = FORECAST_LOOKBACK_DAYS,
    target_pct: float = 90.0,
    min_points: int = FORECAST_MIN_POINTS,
) -> list[dict]:
    """Project subnet exhaustion from the trend of recent snapshots.

    Per (subnet, vrf), take the trend of the utilization_pct samples in the
    lookback window and project days-until-target
    (``netcontrol.ipam_forecast.forecast_to_target``). Subnets with fewer than
    `min_points` samples, or less history than that rule needs, are reported
    with status="insufficient_data" so the report always covers the full
    inventory.
    """
    window, window_args = _time_compare("captured_at", ">=", _days_ago(lookback_days))
    db = await _dbcore.get_db()
    try:
        clauses = [window]
        params: list = [*window_args]
        if vrf_name is not None:
            clauses.append("vrf_name = ?")
            params.append(vrf_name)
        where = " WHERE " + " AND ".join(clauses)
        cur = await db.execute(
            f"SELECT subnet, vrf_name, captured_at, total, used, reserved, "
            f"pending, free, utilization_pct FROM ipam_subnet_utilization{where} "
            f"ORDER BY subnet, vrf_name, captured_at ASC",
            tuple(params),
        )
        snapshot_rows = rows_to_list(await cur.fetchall())
    finally:
        await db.close()

    grouped: dict[tuple[str, str], list[dict]] = {}
    for r in snapshot_rows:
        key = ((r.get("subnet") or "").strip(), (r.get("vrf_name") or "").strip())
        grouped.setdefault(key, []).append(r)

    rows: list[dict] = []
    for (subnet, vrf), samples in grouped.items():
        if not subnet:
            continue
        latest = samples[-1]
        latest_pct = float(latest.get("utilization_pct") or 0.0)
        forecast = forecast_to_target(
            [(s.get("captured_at"), s.get("utilization_pct")) for s in samples],
            float(target_pct),
            min_points=int(min_points),
        )
        if forecast is None:
            rows.append(
                {
                    "subnet": subnet,
                    "vrf_name": vrf,
                    "samples": len(samples),
                    "current_utilization_pct": round(latest_pct, 2),
                    "slope_pct_per_day": None,
                    "days_to_target": None,
                    "projected_exhaustion_at": None,
                    "target_pct": float(target_pct),
                    "status": "insufficient_data",
                }
            )
            continue
        slope, days_to_target = forecast.slope_pct_per_day, forecast.days_to_target
        projected_at: str | None = None
        status = "stable"
        if days_to_target is not None and days_to_target > 0:
            projected_dt = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=days_to_target)
            projected_at = projected_dt.isoformat()
            if days_to_target <= 30:
                status = "critical"
            elif days_to_target <= 90:
                status = "warning"
            else:
                status = "ok"
        elif latest_pct >= float(target_pct):
            status = "exhausted"
        rows.append(
            {
                "subnet": subnet,
                "vrf_name": vrf,
                "samples": len(samples),
                "current_utilization_pct": round(latest_pct, 2),
                "slope_pct_per_day": (round(slope, 4) if slope is not None else None),
                "days_to_target": (round(days_to_target, 1) if days_to_target is not None else None),
                "projected_exhaustion_at": projected_at,
                "target_pct": float(target_pct),
                "status": status,
            }
        )
    # Sort: critical first, then by days_to_target ascending (None last).
    status_order = {
        "exhausted": 0,
        "critical": 1,
        "warning": 2,
        "ok": 3,
        "stable": 4,
        "insufficient_data": 5,
    }
    rows.sort(
        key=lambda r: (
            status_order.get(r["status"], 99),
            r["days_to_target"] if r["days_to_target"] is not None else 1e9,
            r["subnet"],
        )
    )
    return rows


async def generate_ipam_history_report_data(
    address: str | None = None,
    hostname: str | None = None,
    vrf_name: str | None = None,
    days: int = 90,
    limit: int = 1000,
) -> list[dict]:
    """Per-IP assignment history rows for forensic/audit reports."""
    window, window_args = _time_compare("started_at", ">=", _days_ago(days))
    clauses = [window]
    params: list = [*window_args]
    if address:
        clauses.append("address = ?")
        params.append(_history_address(address) or address)
    if hostname:
        clauses.append("hostname = ?")
        params.append(hostname)
    if vrf_name is not None:
        clauses.append("vrf_name = ?")
        params.append(vrf_name)
    where = " WHERE " + " AND ".join(clauses)
    params.append(int(limit))
    db = await _dbcore.get_db()
    try:
        cur = await db.execute(
            f"SELECT address, vrf_name, hostname, source_type, source_ref, "
            f"started_at, ended_at, recorded_by, note FROM ipam_ip_history{where} "
            f"ORDER BY started_at DESC LIMIT ?",
            tuple(params),
        )
        rows = rows_to_list(await cur.fetchall())
    finally:
        await db.close()
    out: list[dict] = []
    for r in rows:
        started = r.get("started_at")
        ended = r.get("ended_at")
        duration_s: float | None = None
        if started:
            try:
                s = datetime.fromisoformat(str(started).replace("Z", ""))
                e = (
                    datetime.fromisoformat(str(ended).replace("Z", ""))
                    if ended
                    else datetime.now(UTC).replace(tzinfo=None)
                )
                duration_s = (e - s).total_seconds()
            except ValueError:
                duration_s = None
        out.append(
            {
                "address": r.get("address"),
                "vrf_name": r.get("vrf_name") or "",
                "hostname": r.get("hostname") or "",
                "source_type": r.get("source_type") or "",
                "source_ref": r.get("source_ref") or "",
                "started_at": started,
                "ended_at": ended,
                "duration_hours": (round(duration_s / 3600.0, 2) if duration_s is not None else None),
                "recorded_by": r.get("recorded_by") or "",
                "note": r.get("note") or "",
            }
        )
    return out


# ─────────────────────────────────────────────────────────────────────────────
# IPAM Reconciliation – runs and diffs
# ─────────────────────────────────────────────────────────────────────────────


def _serialize_reconciliation_run(row: dict) -> dict:
    return {
        "id": int(row.get("id") or 0),
        "source_id": int(row.get("source_id") or 0),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "status": row.get("status") or "running",
        "triggered_by": row.get("triggered_by") or "",
        "diff_count": int(row.get("diff_count") or 0),
        "resolved_count": int(row.get("resolved_count") or 0),
        "message": row.get("message") or "",
    }


def _serialize_reconciliation_diff(row: dict) -> dict:
    plexus_state = row.get("plexus_state_json") or "{}"
    ipam_state = row.get("ipam_state_json") or "{}"
    try:
        plexus_obj = json.loads(plexus_state) if isinstance(plexus_state, str) else plexus_state
    except Exception:
        plexus_obj = {}
    try:
        ipam_obj = json.loads(ipam_state) if isinstance(ipam_state, str) else ipam_state
    except Exception:
        ipam_obj = {}
    return {
        "id": int(row.get("id") or 0),
        "run_id": int(row.get("run_id") or 0),
        "source_id": int(row.get("source_id") or 0),
        "address": row.get("address") or "",
        "drift_type": row.get("drift_type") or "",
        "plexus_state": plexus_obj,
        "ipam_state": ipam_obj,
        "resolution": row.get("resolution") or "",
        "resolved_by": row.get("resolved_by") or "",
        "resolved_at": row.get("resolved_at"),
        "resolution_message": row.get("resolution_message") or "",
        "created_at": row.get("created_at"),
    }


async def create_reconciliation_run(source_id: int, triggered_by: str = "") -> dict | None:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO ipam_reconciliation_runs (source_id, status, triggered_by)
               VALUES (?, 'running', ?)""",
            (source_id, triggered_by),
        )
        await db.commit()
        run_id = cursor.lastrowid
        if not run_id:
            return None
        cur2 = await db.execute("SELECT * FROM ipam_reconciliation_runs WHERE id = ?", (run_id,))
        row = await cur2.fetchone()
        return _serialize_reconciliation_run(dict(row)) if row else None
    finally:
        await db.close()


async def finalize_reconciliation_run(
    run_id: int,
    *,
    status: str,
    diff_count: int,
    message: str = "",
) -> None:
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """UPDATE ipam_reconciliation_runs
               SET status = ?, diff_count = ?, message = ?,
                   finished_at = datetime('now')
               WHERE id = ?""",
            (status, int(diff_count), message, run_id),
        )
        await db.commit()
    finally:
        await db.close()


def _drift_identity(address: str, drift_type: str, plexus_state: dict, ipam_state: dict) -> tuple:
    """What makes two records the same drift: the values it compares. Row ids
    and descriptions are left out (a sync replaces every allocation row)."""
    return (
        address,
        drift_type,
        str(plexus_state.get("hostname") or "").strip().lower(),
        str(ipam_state.get("dns_name") or "").strip().lower(),
        str(ipam_state.get("status") or "").strip().lower(),
    )


async def record_reconciliation_diffs(*, run_id: int, source_id: int, drifts: list[dict]) -> list[dict]:
    """Store the drifts a run found, in one transaction, and return those
    that are open.

    A drift somebody ignored is not opened again. One that is already open
    keeps its row (and id), moved to this run with the current values; further
    open copies of it are removed. An open drift the run no longer finds is
    closed as ``cleared``; it was nobody's action, so no run counts it as
    resolved.
    """
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """SELECT id, address, drift_type, resolution, plexus_state_json, ipam_state_json
               FROM ipam_reconciliation_diffs
               WHERE source_id = ? AND (resolution IS NULL OR resolution IN ('', 'ignored'))
               ORDER BY id DESC""",
            (source_id,),
        )
        ignored: set[tuple] = set()
        open_rows: dict[tuple[str, str], list[int]] = {}
        for raw in await cursor.fetchall():
            row = _serialize_reconciliation_diff(dict(raw))
            if row["resolution"]:
                ignored.add(_drift_identity(row["address"], row["drift_type"], row["plexus_state"], row["ipam_state"]))
            else:
                open_rows.setdefault((row["address"], row["drift_type"]), []).append(row["id"])

        recorded: list[dict] = []
        for drift in drifts:
            address, drift_type = drift["address"], drift["drift_type"]
            plexus_state = drift.get("plexus_state") or {}
            ipam_state = drift.get("ipam_state") or {}
            existing = open_rows.pop((address, drift_type), [])
            if _drift_identity(address, drift_type, plexus_state, ipam_state) not in ignored:
                recorded.append(drift)
                states = (
                    json.dumps(plexus_state, separators=(",", ":")),
                    json.dumps(ipam_state, separators=(",", ":")),
                )
                if existing:
                    await db.execute(
                        """UPDATE ipam_reconciliation_diffs
                           SET run_id = ?, plexus_state_json = ?, ipam_state_json = ?
                           WHERE id = ? AND (resolution IS NULL OR resolution = '')""",
                        (run_id, *states, existing[0]),
                    )
                    existing = existing[1:]
                else:
                    await db.execute(
                        """INSERT INTO ipam_reconciliation_diffs
                           (run_id, source_id, address, drift_type,
                            plexus_state_json, ipam_state_json)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (run_id, source_id, address, drift_type, *states),
                    )
            for diff_id in existing:
                await db.execute(
                    """DELETE FROM ipam_reconciliation_diffs
                       WHERE id = ? AND (resolution IS NULL OR resolution = '')""",
                    (diff_id,),
                )
        # What is left was open and is not drift any more.
        for diff_id in (i for ids in open_rows.values() for i in ids):
            await db.execute(
                """UPDATE ipam_reconciliation_diffs
                   SET resolution = 'cleared', resolved_at = datetime('now'),
                       resolution_message = 'No longer found by a reconciliation run'
                   WHERE id = ? AND (resolution IS NULL OR resolution = '')""",
                (diff_id,),
            )
        await db.commit()
        return recorded
    finally:
        await db.close()


async def list_reconciliation_runs(
    source_id: int | None = None,
    limit: int = 50,
) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        if source_id is not None:
            cursor = await db.execute(
                """SELECT * FROM ipam_reconciliation_runs
                   WHERE source_id = ?
                   ORDER BY started_at DESC, id DESC
                   LIMIT ?""",
                (source_id, int(max(1, limit))),
            )
        else:
            cursor = await db.execute(
                """SELECT * FROM ipam_reconciliation_runs
                   ORDER BY started_at DESC, id DESC
                   LIMIT ?""",
                (int(max(1, limit)),),
            )
        return [_serialize_reconciliation_run(dict(r)) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def list_reconciliation_diffs(
    *,
    source_id: int | None = None,
    run_id: int | None = None,
    open_only: bool = True,
    limit: int = 500,
) -> list[dict]:
    clauses: list[str] = []
    params: list = []
    if source_id is not None:
        clauses.append("source_id = ?")
        params.append(source_id)
    if run_id is not None:
        clauses.append("run_id = ?")
        params.append(run_id)
    if open_only:
        clauses.append("(resolution IS NULL OR resolution = '')")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(int(max(1, limit)))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT * FROM ipam_reconciliation_diffs
                {where}
                ORDER BY id DESC
                LIMIT ?""",
            tuple(params),
        )
        return [_serialize_reconciliation_diff(dict(r)) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_reconciliation_diff(diff_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM ipam_reconciliation_diffs WHERE id = ?", (diff_id,))
        row = await cursor.fetchone()
        return _serialize_reconciliation_diff(dict(row)) if row else None
    finally:
        await db.close()


async def mark_reconciliation_diff_resolved(
    diff_id: int,
    *,
    resolution: str,
    resolved_by: str,
    message: str = "",
) -> dict | None:
    """Close an open diff; ``None`` when it is gone or already closed, so two
    requests for one diff record and count it once."""
    db = await _dbcore.get_db()
    try:
        updated = await db.execute(
            """UPDATE ipam_reconciliation_diffs
               SET resolution = ?, resolved_by = ?, resolution_message = ?,
                   resolved_at = datetime('now')
               WHERE id = ? AND (resolution IS NULL OR resolution = '')""",
            (resolution, resolved_by, message, diff_id),
        )
        await db.commit()
        if not updated.rowcount:
            return None
        cursor = await db.execute("SELECT * FROM ipam_reconciliation_diffs WHERE id = ?", (diff_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        diff = _serialize_reconciliation_diff(dict(row))
        # Bump resolved counter on parent run
        await db.execute(
            """UPDATE ipam_reconciliation_runs
               SET resolved_count = resolved_count + 1
               WHERE id = ?""",
            (diff.get("run_id"),),
        )
        await db.commit()
        return diff
    finally:
        await db.close()


# ─────────────────────────────────────────────────────────────────────────────
# DHCP – Servers, Scopes, and Leases
# ─────────────────────────────────────────────────────────────────────────────


def _serialize_dhcp_server(row: dict) -> dict:
    return {
        "id": int(row.get("id") or 0),
        "provider": row.get("provider") or "",
        "name": row.get("name") or "",
        "base_url": row.get("base_url") or "",
        "auth_type": row.get("auth_type") or "",
        "notes": row.get("notes") or "",
        "enabled": bool(row.get("enabled")),
        "verify_tls": bool(row.get("verify_tls", 1)),
        "last_sync_at": row.get("last_sync_at"),
        "last_sync_status": row.get("last_sync_status") or "never",
        "last_sync_message": row.get("last_sync_message") or "",
        "created_by": row.get("created_by") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "scope_count": int(row.get("scope_count") or 0),
        "lease_count": int(row.get("lease_count") or 0),
        "has_auth_config": bool(row.get("auth_config_enc")),
    }


async def list_dhcp_servers(enabled_only: bool = False) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        where = " WHERE s.enabled = 1" if enabled_only else ""
        cursor = await db.execute(
            f"""SELECT s.*,
                       (SELECT COUNT(*) FROM dhcp_scopes p WHERE p.server_id = s.id) AS scope_count,
                       (SELECT COUNT(*) FROM dhcp_leases l WHERE l.server_id = s.id) AS lease_count
                FROM dhcp_servers s
                {where}
                ORDER BY s.provider ASC, s.name ASC"""
        )
        return [_serialize_dhcp_server(dict(r)) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_dhcp_server(server_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT s.*,
                      (SELECT COUNT(*) FROM dhcp_scopes p WHERE p.server_id = s.id) AS scope_count,
                      (SELECT COUNT(*) FROM dhcp_leases l WHERE l.server_id = s.id) AS lease_count
               FROM dhcp_servers s
               WHERE s.id = ?""",
            (server_id,),
        )
        row = await cursor.fetchone()
        return _serialize_dhcp_server(dict(row)) if row else None
    finally:
        await db.close()


async def create_dhcp_server(
    provider: str,
    name: str,
    base_url: str = "",
    auth_type: str = "none",
    auth_config: dict | None = None,
    notes: str = "",
    enabled: bool = True,
    verify_tls: bool = True,
    created_by: str = "",
) -> dict | None:
    from routes.crypto import encrypt as _enc

    auth_config_enc = ""
    if auth_config:
        auth_config_enc = _enc(json.dumps(auth_config, separators=(",", ":")))

    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO dhcp_servers
               (provider, name, base_url, auth_type, auth_config_enc,
                notes, enabled, verify_tls, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                provider,
                name,
                base_url,
                auth_type,
                auth_config_enc,
                notes,
                int(bool(enabled)),
                int(bool(verify_tls)),
                created_by,
            ),
        )
        await db.commit()
        return await get_dhcp_server(cursor.lastrowid)
    finally:
        await db.close()


async def update_dhcp_server(server_id: int, **kwargs) -> dict | None:
    from routes.crypto import encrypt as _enc

    allowed = {
        "provider",
        "name",
        "base_url",
        "auth_type",
        "notes",
        "enabled",
        "verify_tls",
        "last_sync_at",
        "last_sync_status",
        "last_sync_message",
    }
    sets: list[str] = []
    vals: list = []

    auth_config = kwargs.pop("auth_config", None)
    if auth_config is not None:
        enc = _enc(json.dumps(auth_config, separators=(",", ":")))
        sets.append("auth_config_enc = ?")
        vals.append(enc)

    for key, value in kwargs.items():
        if key not in allowed or value is None:
            continue
        if key in ("enabled", "verify_tls"):
            value = int(bool(value))
        sets.append(f"{key} = ?")
        vals.append(value)

    if not sets:
        return await get_dhcp_server(server_id)

    sets.append("updated_at = datetime('now')")
    db = await _dbcore.get_db()
    try:
        sql, sql_params = _safe_dynamic_update("dhcp_servers", sets, vals, "id = ?", server_id)
        await db.execute(sql, sql_params)
        await db.commit()
        return await get_dhcp_server(server_id)
    finally:
        await db.close()


async def delete_dhcp_server(server_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM dhcp_servers WHERE id = ?", (server_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def get_dhcp_server_auth_config(server_id: int) -> dict:
    from routes.crypto import decrypt as _dec

    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT auth_config_enc FROM dhcp_servers WHERE id = ?",
            (server_id,),
        )
        row = await cursor.fetchone()
        if not row or not row[0]:
            return {}
        try:
            return json.loads(_dec(row[0]))
        except Exception:
            return {}
    finally:
        await db.close()


async def replace_dhcp_server_snapshot(
    server_id: int,
    scopes: list[dict],
    leases: list[dict],
    sync_status: str = "success",
    sync_message: str = "",
) -> dict:
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM dhcp_scopes WHERE server_id = ?", (server_id,))
        await db.execute("DELETE FROM dhcp_leases WHERE server_id = ?", (server_id,))

        # One executemany per table: a server can report thousands of leases.
        # INSERT OR IGNORE still skips each duplicate row on its own, and the
        # counts stay "rows offered", as they were with a statement per row.
        scope_rows = []
        for sc in scopes:
            subnet = (sc.get("subnet") or "").strip()
            if not subnet:
                continue
            scope_rows.append(
                (
                    server_id,
                    str(sc.get("external_id") or ""),
                    subnet,
                    sc.get("name") or "",
                    sc.get("range_start") or "",
                    sc.get("range_end") or "",
                    int(sc.get("total_addresses") or 0),
                    int(sc.get("used_addresses") or 0),
                    int(sc.get("free_addresses") or 0),
                    sc.get("state") or "",
                    json.dumps(sc.get("metadata") or {}, separators=(",", ":")),
                )
            )
        if scope_rows:
            await db.executemany(
                """INSERT OR IGNORE INTO dhcp_scopes
                   (server_id, external_id, subnet, name, range_start, range_end,
                    total_addresses, used_addresses, free_addresses, state, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                scope_rows,
            )

        lease_rows = []
        for lease in leases:
            address = (lease.get("address") or "").strip()
            if not address:
                continue
            lease_rows.append(
                (
                    server_id,
                    lease.get("scope_subnet") or "",
                    address,
                    lease.get("mac_address") or "",
                    lease.get("hostname") or "",
                    lease.get("client_id") or "",
                    lease.get("state") or "",
                    lease.get("starts_at") or None,
                    lease.get("ends_at") or None,
                    json.dumps(lease.get("metadata") or {}, separators=(",", ":")),
                )
            )
        if lease_rows:
            await db.executemany(
                """INSERT OR IGNORE INTO dhcp_leases
                   (server_id, scope_subnet, address, mac_address, hostname,
                    client_id, state, starts_at, ends_at, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                lease_rows,
            )
        scope_count = len(scope_rows)
        lease_count = len(lease_rows)

        now_iso = datetime.now(UTC).isoformat()
        await db.execute(
            """UPDATE dhcp_servers
               SET last_sync_at = ?, last_sync_status = ?,
                   last_sync_message = ?, updated_at = ?
               WHERE id = ?""",
            (now_iso, sync_status, sync_message, now_iso, server_id),
        )
        await db.commit()
        return {"scopes": scope_count, "leases": lease_count}
    finally:
        await db.close()


async def set_dhcp_server_sync_status(
    server_id: int,
    status: str,
    message: str = "",
) -> None:
    db = await _dbcore.get_db()
    try:
        now_iso = datetime.now(UTC).isoformat()
        await db.execute(
            """UPDATE dhcp_servers
               SET last_sync_status = ?, last_sync_message = ?,
                   last_sync_at = ?, updated_at = ?
               WHERE id = ?""",
            (status, message, now_iso, now_iso, server_id),
        )
        await db.commit()
    finally:
        await db.close()


async def list_dhcp_scopes(server_id: int | None = None) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        if server_id is not None:
            cursor = await db.execute(
                """SELECT * FROM dhcp_scopes WHERE server_id = ?
                   ORDER BY subnet""",
                (server_id,),
            )
        else:
            cursor = await db.execute("SELECT * FROM dhcp_scopes ORDER BY server_id, subnet")
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        await db.close()


# A search text that is a MAC or a part of one: colon or dash pairs, or the
# dotted and dashed groups of four or six digits, or four or more bare digits.
_MAC_PAIRS = re.compile(r"[0-9a-f]{1,2}([:-])(?:[0-9a-f]{2}\1)*[0-9a-f]{0,2}")
_MAC_GROUPS = re.compile(r"[0-9a-f]{1,6}(?:[.-][0-9a-f]{0,6})+")
_MAC_BARE = re.compile(r"[0-9a-f]{4,12}")


def _mac_search_patterns(text: str) -> list[str]:
    """The ``LIKE`` patterns ``text`` searches MAC addresses for, each over
    the 12 digits of a MAC with no separators (none: it is no MAC, or a part
    no MAC can hold). Bare digits match anywhere. Digits written with
    separators match only where the separators fall in a MAC written that
    way: ``53:0c`` is the bytes ``53`` and ``0c``, not a part of ``05:30:c0``."""
    text = text.lower()
    if _MAC_BARE.fullmatch(text):
        return [like_contains(text)]
    parts = re.split(r"[.:-]", text)
    if _MAC_PAIRS.fullmatch(text):
        group = 2
    elif _MAC_GROUPS.fullmatch(text):
        group = next((n for n in (6, 4) if any(len(part) == n for part in parts)), 0)
    else:
        group = 0
    if not group:
        return []
    digits = "".join(parts)
    if len(parts[0]) > group or len(parts[-1]) > group or any(len(part) != group for part in parts[1:-1]):
        # Groups of mixed sizes say nothing of where they fall.
        return [like_contains(digits)]
    # The first separator falls on a group boundary of the MAC.
    return ["_" * start + digits + "%" for start in range(12 - len(digits) + 1) if (start + len(parts[0])) % group == 0]


def _dhcp_lease_where(
    server_id: int | None, scope_subnet: str | None, q: str | None, server_ids: Iterable[int] | None
) -> tuple[str, list]:
    """The ``WHERE`` of ``list_dhcp_leases`` and ``count_dhcp_leases``."""
    clauses: list[str] = []
    params: list = []
    if server_id is not None:
        clauses.append("server_id = ?")
        params.append(server_id)
    if server_ids is not None:
        ids = sorted({int(i) for i in server_ids})
        clauses.append(f"server_id IN ({','.join('?' * len(ids))})" if ids else "1 = 0")
        params.extend(ids)
    if scope_subnet:
        clauses.append("scope_subnet = ?")
        params.append(scope_subnet)
    text = str(q or "").strip()
    if text:
        found = [search_clause(("address", "hostname"), text, params)]
        # A whole IPv6 address written long still matches the stored short form.
        addr = _parse_address(text)
        if addr is not None:
            found.append("LOWER(address) = ?")
            params.append(str(addr).lower())
        for pattern in _mac_search_patterns(text):
            # Stored MACs are compared without separators, however they were written.
            found.append("REPLACE(REPLACE(REPLACE(LOWER(mac_address), ':', ''), '-', ''), '.', '') LIKE ?")
            params.append(pattern)
        clauses.append("(" + " OR ".join(found) + ")")
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


async def list_dhcp_leases(
    server_id: int | None = None,
    scope_subnet: str | None = None,
    limit: int | None = 500,
    *,
    q: str | None = None,
    offset: int = 0,
    server_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Leases by address. ``q``: a part of an address, MAC (any common
    format) or host name. ``server_ids`` (``None``: every server) limits the
    rows to those DHCP servers, before ``offset`` and ``limit``.
    ``limit`` ``None``: every match, from the first (no ``offset``)."""
    where, params = _dhcp_lease_where(server_id, scope_subnet, q, server_ids)
    page_sql = ""
    if limit is not None:
        page_sql = " LIMIT ? OFFSET ?"
        params += [int(max(1, min(limit, 5000))), max(0, int(offset))]
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT * FROM dhcp_leases{where} ORDER BY address, id{page_sql}",  # nosec B608 - fixed fragments, placeholders only
            tuple(params),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        await db.close()


async def count_dhcp_leases(
    server_id: int | None = None,
    scope_subnet: str | None = None,
    *,
    q: str | None = None,
    server_ids: Iterable[int] | None = None,
) -> int:
    """How many leases ``list_dhcp_leases`` matches, over every page."""
    where, params = _dhcp_lease_where(server_id, scope_subnet, q, server_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT COUNT(*) AS n FROM dhcp_leases{where}",  # nosec B608 - fixed fragments, placeholders only
            tuple(params),
        )
        row = await cursor.fetchone()
        return int(row["n"]) if row else 0
    finally:
        await db.close()
