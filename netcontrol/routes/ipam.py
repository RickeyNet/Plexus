"""ipam.py -- Lightweight IPAM overview, drilldown, and external sync routes.

Object scope: a scoped caller sees the subnets of the hosts in their
inventory groups and the prefixes and IP addresses of their tenants
(``subnet_scope``); every write here is admin only.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

import netcontrol.routes.state as state
from netcontrol import xlsx
from netcontrol.bulk_import import DNS_NAME_MAX
from netcontrol.data_validation import enforce as enforce_validation_rules
from netcontrol.endpoint_watch import fresh_for
from netcontrol.ipam_conflict_alerts import clear_conflict_alerts, read_live_conflicts
from netcontrol.ipam_export import subnets_workbook
from netcontrol.ipam_scope import parse_sync_scope
from netcontrol.ipam_snapshots import clear_fill_alerts, subnet_forecast, wake_ipam_snapshots
from netcontrol.object_scope import (
    ObjectScope,
    filter_rows,
    readable_host_ids,
    request_scope,
    scope_exempt,
    scoped,
    sql_condition,
)
from netcontrol.prefix_index import longest_prefix_match
from netcontrol.routes.custom_fields import attach_custom_data, matching_keys
from netcontrol.routes.device_model import check_device_values
from netcontrol.routes.ipam_adapters import (
    COLLECTION_FED_MESSAGE,
    IpamAdapterError,
    collect_ipam_snapshot,
    get_ipam_provider_catalog,
    is_collection_fed,
    normalize_ipam_provider,
)
from netcontrol.routes.ipam_model import resolve_prefix_namespace
from netcontrol.routes.ipam_push import push_inventory_host_allocation
from netcontrol.routes.ipam_reconciliation import (
    BULK_RESOLUTIONS,
    BULK_RESOLVE_MAX,
    VALID_RESOLUTIONS,
    resolve_diff as reconcile_resolve_diff,
    run_reconciliation,
)
from netcontrol.routes.meraki_topology import ipam_subnets as topology_subnets
from netcontrol.routes.shared import _audit, _corr_id, _get_session, admin_session, caller_features, time_param
from netcontrol.routes.topology_availability import PROVIDER_LABELS
from netcontrol.schedule_wake import ScheduleWake
from netcontrol.secret_fields import refuse_endpoint_secret_reuse
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.ipam")

# Most device interface addresses a subnet drill-down lists.
SUBNET_INTERFACES_LIMIT = 1024
# Longest VRF name the subnet drill-down and an allocation added there take.
VRF_QUERY_MAX = 200

# The feature that shows MAC addresses and the switch ports they were learned
# on (MAC Tracking): a seen address shows its MAC and location only to a
# caller who has it as well as ``ipam``.
MAC_TRACKING_FEATURE = "mac-tracking"


async def sees_mac_tracking(request: Request | None) -> bool:
    """Whether the caller may see MAC addresses and switch ports (an admin,
    the API token, or a user with ``MAC_TRACKING_FEATURE``). ``None`` (an
    in-process caller such as ChatOps): no."""
    if request is None:
        return False
    features = await caller_features(request)
    return features is None or MAC_TRACKING_FEATURE in features


# What ``_ipam_sync_loop`` (``netcontrol/app.py``) waits on between passes; a
# change of the sync schedule wakes it, so a new interval applies at once.
SYNC_WAKE = ScheduleWake()


def wake_ipam_sync() -> None:
    """Ask the scheduled sync loop to read its schedule again now."""
    SYNC_WAKE.wake()


def _checked_sync_scope(provider: str | None, text: str | None) -> str:
    """``text`` stripped, or a 400 naming the bad key or CIDR (shown under
    the Sync Scope field)."""
    cleaned = str(text or "").strip()
    try:
        parse_sync_scope(provider, cleaned)
    except ValueError as exc:
        message = str(exc)
        raise HTTPException(status_code=400, detail={"message": message, "fields": {"sync_scope": message}}) from None
    return cleaned


class IpamSyncConfigUpdate(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None


class IpamSnapshotConfigUpdate(BaseModel):
    """A change of the snapshot schedule and the subnet fill alerts (auth
    setting ``ipam_snapshot``; ``netcontrol/ipam_snapshots.py``). A value
    out of its bounds is a 422; a warning threshold not below the critical
    one a 400."""

    enabled: bool | None = None
    interval_hours: int | None = Field(default=None, ge=state.IPAM_SNAPSHOT_MIN_HOURS, le=state.IPAM_SNAPSHOT_MAX_HOURS)
    alerts_enabled: bool | None = None
    warning_pct: int | None = Field(default=None, ge=1, le=99)
    critical_pct: int | None = Field(default=None, ge=2, le=100)
    forecast_days: int | None = Field(default=None, ge=0, le=state.IPAM_SNAPSHOT_MAX_FORECAST_DAYS)


class IpamSourceCreate(BaseModel):
    provider: str
    name: str
    base_url: str
    auth_type: str = "token"
    auth_config: dict = Field(default_factory=dict)
    sync_scope: str = ""
    notes: str = ""
    enabled: bool = True
    push_enabled: bool = False
    verify_tls: bool = True
    auto_reconcile: bool = False


class IpamSourceUpdate(BaseModel):
    provider: str | None = None
    name: str | None = None
    base_url: str | None = None
    auth_type: str | None = None
    auth_config: dict | None = None
    sync_scope: str | None = None
    notes: str | None = None
    enabled: bool | None = None
    push_enabled: bool | None = None
    verify_tls: bool | None = None
    auto_reconcile: bool | None = None


class IpamReservationCreate(BaseModel):
    start_ip: str
    end_ip: str | None = None
    reason: str = "Reserved range"


class IpamPrefixCreate(BaseModel):
    subnet: str
    description: str = ""
    vrf: str = ""
    notes: str = ""
    tenant_id: int | None = None
    # The namespace (migration 0110); none: the VRF's, else Global.
    namespace_id: int | None = None


class IpamAllocationCreate(BaseModel):
    address: str
    # As long as the CSV import's ``dns_name`` may be.
    hostname: str = Field(default="", max_length=DNS_NAME_MAX)
    description: str = ""
    tenant_id: int | None = None
    # The VRF the address is allocated in ("" the global table), as long as
    # the drill-down's ``vrf`` may be; trimmed.
    vrf_name: str = Field(default="", max_length=VRF_QUERY_MAX)


class IpamPrefixUpdate(BaseModel):
    """What to change on a prefix; a field left out stays as it is.
    ``tenant_id`` ``null`` clears the tenant, ``""`` clears a description,
    site or VLAN. The CIDR and VRF are the prefix's key and never change."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: int | None = None
    description: str = ""
    site: str = ""
    vlan: str = ""

    @model_validator(mode="after")
    def _names_a_field(self) -> IpamPrefixUpdate:
        if not self.model_fields_set:
            raise ValueError("Give tenant_id, description, site or vlan")
        return self


class IpamAllocationUpdate(BaseModel):
    """What to change on an IP allocation; a field left out stays as it is.
    ``tenant_id`` ``null`` clears the tenant, ``""`` clears a host name or
    description."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: int | None = None
    hostname: str = Field(default="", max_length=DNS_NAME_MAX)
    description: str = ""

    @model_validator(mode="after")
    def _names_a_field(self) -> IpamAllocationUpdate:
        if not self.model_fields_set:
            raise ValueError("Give tenant_id, hostname or description")
        return self


class IpamReconciliationResolve(BaseModel):
    resolution: str
    note: str = ""


class IpamReconciliationBulkResolve(BaseModel):
    diff_ids: list[int] = Field(min_length=1, max_length=BULK_RESOLVE_MAX)
    resolution: str


class IpamAllocateRequest(BaseModel):
    subnet: str
    vrf_name: str = ""
    hostname: str = Field(default="", max_length=DNS_NAME_MAX)
    description: str = ""
    source_id: int | None = None
    push: bool = False
    ttl_seconds: int = 900


def _serialize_source(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "provider": row.get("provider"),
        "name": row.get("name"),
        "base_url": row.get("base_url"),
        "auth_type": row.get("auth_type"),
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


# ── Object scope ─────────────────────────────────────────────────────────────


async def overview_filters(caller: ObjectScope | Request | None) -> dict:
    """Keyword arguments of ``db.get_ipam_overview`` (and, without
    ``prefix_scope``, of ``db.get_ipam_subnet_detail``) for the caller's
    object scope: ``{}`` for an unrestricted caller, else the hosts of the
    readable inventory groups and the prefixes and IP addresses of the
    readable tenants. ``caller``: the request, or the ``ObjectScope`` of a
    caller without one."""
    scope = caller if isinstance(caller, ObjectScope) else await request_scope(caller)
    if scope.unrestricted:
        return {}
    return {
        "group_ids": scope.read_groups,
        "prefix_scope": await sql_condition("ipam_prefix", scope, alias="p"),
        "allocation_scope": await sql_condition("ipam_allocation", scope, alias="a"),
    }


class SubnetScope:
    """The subnets (with their VRF) of the IPAM overview a scoped caller
    sees: those of the hosts in their inventory groups and of the prefixes
    in their scope. Cloud and topology subnets are not in it."""

    def __init__(self, subnets: Iterable[dict]) -> None:
        self.pairs: set[tuple[str, str]] = set()
        self.networks: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, str]] = []
        for row in subnets:
            try:
                net = ipaddress.ip_network(str(row.get("subnet") or "").strip(), strict=False)
            except ValueError:
                continue
            vrf = str(row.get("vrf_name") or "").strip()
            self.pairs.add((str(net), vrf))
            self.networks.append((net, vrf))
        self.subnets: set[str] = {sn for sn, _ in self.pairs}

    def has_subnet(self, subnet: str, vrf: str | None = None) -> bool:
        """``subnet`` (any VRF when ``vrf`` is ``None``) is in scope."""
        try:
            key = str(ipaddress.ip_network(str(subnet).strip(), strict=False))
        except ValueError:
            return False
        return key in self.subnets if vrf is None else (key, vrf.strip()) in self.pairs

    def has_address(self, address: str, vrf: str | None = None) -> bool:
        """``address`` lies in a subnet in scope (of ``vrf`` when given)."""
        try:
            addr = ipaddress.ip_address(str(address).strip().split("/")[0])
        except ValueError:
            return False
        want = None if vrf is None else vrf.strip()
        return any(
            net.version == addr.version and addr in net and (want is None or v == want) for net, v in self.networks
        )


async def subnet_scope(request: Request) -> SubnetScope | None:
    """The subnets a scoped caller sees (``None``: unrestricted, every
    subnet), read once per request."""
    scope = await request_scope(request)
    if scope.unrestricted:
        return None
    state_obj = getattr(request, "state", None)
    cached = getattr(state_obj, "ipam_subnet_scope", None)
    if isinstance(cached, SubnetScope):
        return cached
    overview = await db.get_ipam_overview(
        include_cloud=False, include_external=True, seen=False, **await overview_filters(request)
    )
    view = SubnetScope(overview.get("subnets", []))
    if state_obj is not None:
        state_obj.ipam_subnet_scope = view
    return view


# The names a subnet's holders are shown by (``used_by``): the inventory, a
# subnet defined in Plexus, and an external IPAM system by its product name.
USED_BY_INVENTORY = "On-prem"
USED_BY_INFERRED = "On-prem (inferred)"
USED_BY_LOCAL = "Plexus"
_IPAM_PROVIDER_NAMES = {p["id"]: p["name"] for p in get_ipam_provider_catalog()}


def used_by(row: dict) -> list[str]:
    """Who holds a subnet of the overview, by name and each once: on-prem
    devices with an interface in it (or, for a subnet only guessed from
    host addresses, the inferred on-prem name), every cloud (AWS, Azure,
    GCP) and topology vendor (Meraki, Cato...) with it, Plexus when it is
    defined here, and every external IPAM system that lists it. Inventory
    hosts with an address in a subnet are addresses in use, not a holder."""
    kinds = row.get("source_types") or []
    names: list[str] = []
    if "inventory" in kinds:
        names.append(USED_BY_INFERRED if row.get("inferred") else USED_BY_INVENTORY)
    for provider in [*(row.get("cloud_providers") or []), *(row.get("topology_providers") or [])]:
        names.append(PROVIDER_LABELS.get(provider, provider))
    if "local" in kinds:
        names.append(USED_BY_LOCAL)
    for provider in row.get("external_providers") or []:
        names.append(_IPAM_PROVIDER_NAMES.get(provider) or PROVIDER_LABELS.get(provider, provider))
    return list(dict.fromkeys(names))


def _subnet_key(row: dict) -> str:
    """The custom-data key of an overview or detail row (no data for a row
    whose subnet does not parse)."""
    try:
        return db.prefix_key(row["subnet"], row.get("vrf_name"))
    except ValueError:
        return ""


@router.get("/api/ipam/overview")
@scoped("list")
async def ipam_overview_api(
    request: Request,
    group_id: int | None = Query(default=None),
    include_cloud: bool = Query(default=True),
    include_external: bool = Query(default=True),
    include_topology: bool = Query(default=True),
    include_inferred: bool = Query(default=False),
):
    """The address space of every source: the interface subnets of
    inventory devices, cloud networks and their subnets, external and local
    IPAM prefixes and, with ``include_topology``, the subnets of the latest
    Topology collections (Meraki VLANs, LANs and SVIs, Cato and Appgate
    network ranges, the connected subnets of FMC, Panorama and OPNsense
    firewalls, VPN address pools, the ranges Meraki VLANs are advertised
    into the VPN as). The ranges sites and VPCs hold that overlap are
    classified by reach (routed, local, VPN NAT; a reach rule sets it where
    the platform reports none): ``range_groups`` lists each range several
    of them hold once, ``overlaps`` the ranges inside another's range, and
    ``cloud_ranges`` the site ranges inside a VPC or VNet that are no
    finding (a site that sits in the network; address space no subnet of
    it uses). ``include_inferred`` adds the /24 (or /64) guessed for inventory hosts
    that no subnet holds.

    Each subnet names who holds it (``used_by``: "On-prem", "AWS",
    "Meraki", "Plexus", "NetBox"...). ``group_id`` lists only the subnets
    with hosts or device interfaces of that inventory group, each still
    with its other holders.

    Each subnet carries its ``tags`` and ``custom_fields``; ``tag=`` and
    ``cf.<key>=`` keep only the matching subnets. The summary counts are
    those of the whole address space, whatever narrows the list."""
    overview, _cloud, _topology = await read_overview(
        request, group_id, include_cloud, include_external, include_topology, include_inferred
    )
    return overview


async def read_overview(
    caller: ObjectScope | Request,
    group_id: int | None,
    include_cloud: bool,
    include_external: bool,
    include_topology: bool,
    include_inferred: bool,
    *,
    every_name: bool = False,
    holder: str = "",
    holder_only: bool = False,
) -> tuple[dict, bool, bool]:
    """The IPAM overview ``caller`` may read (the request, or the
    ``ObjectScope`` of a caller without one: the MCP tool ``ipam_subnets``,
    which has no ``tag=`` / ``cf.<key>=`` filters), its subnets narrowed to
    those with hosts or device interfaces of ``group_id`` and by the request's ``tag=`` /
    ``cf.<key>=`` filters, each with who holds it (``used_by``), its tags
    and custom fields; and whether cloud and topology subnets are in it
    (never for a scoped caller). ``every_name`` lists every gateway, cloud
    resource and topology site of a subnet, not a preview. ``holder`` keeps
    the subnets that holder (a ``used_by`` name such as "Meraki") holds;
    with ``holder_only``, those no other holder holds."""
    if group_id is not None and group_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid inventory group id")
    keys = None if isinstance(caller, ObjectScope) else await matching_keys("prefix", caller.query_params)
    filters = await overview_filters(caller)
    if filters:
        # Cloud and topology subnets belong to no inventory group or tenant.
        include_cloud = include_topology = False
    if every_name:
        filters["preview"] = None
    overview = await db.get_ipam_overview(
        group_id=group_id,
        include_cloud=include_cloud,
        include_external=include_external,
        topology_subnets=await topology_subnets() if include_topology else None,
        include_inferred=include_inferred,
        # Only the ranges of sites and cloud networks have a reach.
        reach_rules=await db.list_ipam_reach_rules() if include_cloud or include_topology else None,
        **filters,
    )
    subnets = overview.get("subnets", [])
    if group_id is not None:
        # The group's subnets: the ranges its hosts and device interfaces are
        # in, not every cloud and topology subnet beside them.
        subnets = [s for s in subnets if s.get("inventory_host_count") or s.get("gateway_count")]
    if keys is not None:
        subnets = [s for s in subnets if _subnet_key(s) in keys]
    overview["subnets"] = subnets
    for subnet in subnets:
        subnet["used_by"] = used_by(subnet)
    if holder:
        subnets = [s for s in subnets if holder in s["used_by"] and (not holder_only or len(s["used_by"]) == 1)]
        overview["subnets"] = subnets
    await attach_custom_data("prefix", subnets, _subnet_key)
    return overview, include_cloud, include_topology


@router.get("/api/ipam/export")
@scoped("list")
async def export_ipam_subnets_api(
    request: Request,
    group_id: int | None = Query(default=None),
    include_cloud: bool = Query(default=True),
    include_external: bool = Query(default=True),
    include_topology: bool = Query(default=True),
    include_inferred: bool = Query(default=False),
    used_by_name: str = Query(default="", alias="used_by", max_length=100),
    used_by_only: bool = Query(default=False),
):
    """Every subnet of the overview as a workbook: **Subnets** (one row per
    subnet and VRF with its capacity, sources, every gateway, cloud resource and
    topology site, the description, source, status and site of its IPAM
    prefixes, its tags and a column per custom field), then **Summary**,
    then one sheet per holder of at least one of those subnets, with the
    rows of the subnets it holds.
    The parameters are those of ``/api/ipam/overview``, the ``tag=`` and
    ``cf.<key>=`` filters included. ``used_by`` keeps the subnets one
    holder holds ("On-prem", "Meraki", "AWS", "NetBox"...), as the Source
    picker of the IPAM page does; with ``used_by_only``, those no other
    holder holds. A scoped caller gets the subnets of their scope."""
    holder = used_by_name.strip()
    overview, include_cloud, include_topology = await read_overview(
        request,
        group_id,
        include_cloud,
        include_external,
        include_topology,
        include_inferred,
        every_name=True,
        holder=holder,
        holder_only=used_by_only,
    )
    records = await filter_rows("ipam_prefix", await db.list_ipam_prefix_records(), request) if include_external else []
    group = ""
    if group_id is not None:
        scope = await request_scope(request)
        row = await db.get_group(group_id) if scope.unrestricted or group_id in scope.read_groups else None
        group = str((row or {}).get("path") or (row or {}).get("name") or f"Group {group_id}")
    now = datetime.now(UTC)
    payload = await asyncio.to_thread(
        subnets_workbook,
        overview,
        records,
        await db.list_custom_fields("prefix"),
        generated_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        group=group,
        source=f"{holder} only" if holder and used_by_only else holder,
        include_cloud=include_cloud,
        include_topology=include_topology,
        include_inferred=include_inferred,
    )
    return Response(
        content=payload,
        media_type=xlsx.XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="ipam-subnets-{now.strftime("%Y%m%d-%H%M")}.xlsx"'},
    )


@router.get("/api/ipam/address/{ip}")
@scoped("list")
async def ipam_address_context_api(
    ip: str,
    vrf: str | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]  # ChatOps calls it directly (unrestricted)
):
    """Return the best-matching subnet, utilization, and conflict status for a given IP.

    When `vrf` is provided, prefer subnets in that VRF and only flag a conflict
    when the duplicate exists in the same VRF - overlapping ranges across
    different VRFs are not real conflicts.

    ``interfaces``: the device interfaces that carry the address (of that VRF
    when `vrf` is provided). ``seen``: when the address was last seen live
    (an ARP or NDP table, a DHCP lease, a Meraki client, a cloud resource
    that holds it; ``None``: not in the last ``seen_window_days`` days),
    with the holder its lease or cloud resource names (``lease``,
    ``cloud``) and, for a caller who has MAC Tracking, its MAC address and
    switch port.
    """
    return await find_address_context(request, ip, vrf, mac_details=await sees_mac_tracking(request))


async def find_address_context(
    caller: ObjectScope | Request | None, ip: str, vrf: str | None = None, *, mac_details: bool = False
) -> dict:
    """The answer of ``GET /api/ipam/address/{ip}``
    (``ipam_address_context_api``) for ``caller``: the request, or the
    ``ObjectScope`` of a caller without one (the MCP tool
    ``ipam_address_lookup``). ``mac_details``: whether the caller may see
    the MAC address and switch port of a seen address. Raises the route's
    ``HTTPException`` for an invalid address."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid IP address") from None

    target_vrf = (vrf or "").strip()

    filters = await overview_filters(caller)
    overview = await db.get_ipam_overview(include_cloud=False, include_external=True, **filters)
    subnets = overview.get("subnets", [])

    candidates: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, dict]] = []
    for s in subnets:
        try:
            candidates.append((ipaddress.ip_network(s["subnet"], strict=False), s))
        except ValueError:
            continue
    # Prefer same-VRF matches; among those (or, without one, among all) the
    # longest prefix.
    best: dict | None = None
    if target_vrf:
        best = longest_prefix_match(
            addr, [(n, s) for n, s in candidates if (s.get("vrf_name") or "").strip() == target_vrf]
        )
    if best is None:
        best = longest_prefix_match(addr, candidates)

    duplicates = overview.get("duplicate_ips", [])
    if target_vrf:
        conflict_entry = next(
            (d for d in duplicates if d.get("ip_address") == ip and (d.get("vrf_name") or "").strip() == target_vrf),
            None,
        )
    else:
        conflict_entry = next((d for d in duplicates if d.get("ip_address") == ip), None)

    sightings = await db.get_seen_addresses(
        str(addr),
        group_ids=filters.get("group_ids"),
        vrf=target_vrf if vrf is not None else None,
        mac_details=mac_details,
    )

    return {
        "ip": ip,
        "vrf_name": target_vrf,
        "matched_subnet": best,
        "is_conflict": conflict_entry is not None,
        "conflict_groups": conflict_entry.get("groups", []) if conflict_entry else [],
        "conflict_vrf": (conflict_entry.get("vrf_name") if conflict_entry else None),
        "interfaces": await db.find_interface_addresses(
            ip, target_vrf or None, host_ids=await readable_host_ids(caller)
        ),
        "seen": sightings[0] if sightings else None,
        "seen_window_days": overview.get("summary", {}).get("seen_window_days"),
    }


@router.get("/api/ipam/live-conflicts")
@scoped("list")
async def ipam_live_conflicts_api(request: Request) -> dict:
    """The addresses two devices answer on now, by VRF and address: those the
    ARP tables of inventory devices hold with different MAC addresses.

    ``netcontrol/ipam_live_conflicts.py`` has the rules that keep out
    virtual router MACs, proxy ARP, replaced network cards and ranges reused
    at separate sites. Each conflict has its ``address``, ``vrf_name``,
    ``subnet`` and ``holders``, one per MAC: the ``mac_address`` ("" without
    MAC Tracking, ``mac_visible``) and ``seen_by``, the devices that hold it
    with the ``interface`` and ``last_seen`` time. ``window_minutes``: how
    old an entry may be. A scoped caller gets what their devices saw.
    """
    window = fresh_for()
    conflicts = await read_live_conflicts(await readable_host_ids(request))
    mac_visible = await sees_mac_tracking(request)
    if not mac_visible:
        for conflict in conflicts:
            for holder in conflict["holders"]:
                holder["mac_address"] = ""
    return {
        "conflicts": conflicts,
        "total": len(conflicts),
        "mac_visible": mac_visible,
        "window_minutes": int(window.total_seconds() // 60),
    }


@router.get("/api/ipam/reclaimable")
@scoped("list")
async def ipam_reclaimable_api(request: Request, days: int | None = Query(default=None, ge=1)) -> dict:
    """Local allocations that may be free to reclaim: a hint, not proof.

    Recorded more than ``days`` days ago, their address not seen on the
    network in that time and on no inventory host or device interface.
    ``silent_subnets``: how many subnets with such allocations were left out
    because nothing at all was seen in them. A ``days`` beyond ``max_days``,
    how far back sightings are kept, is a 400. ``current_only``: the sources
    that keep only their last sync, so an address one of them held before
    that is not known. A scoped caller gets the allocations of their
    tenants, judged by every device. ``last_seen`` is the newest older
    sighting the caller may see, null when there is none. ``days`` left out:
    30, or ``max_days`` when that is less.
    """
    max_days = await db.seen_days_kept()
    if days is None:
        days = max_days
    elif days > max_days:
        kept = f"{max_days} day{'' if max_days == 1 else 's'}"
        raise HTTPException(
            status_code=400,
            detail=f"Plexus can only tell what was seen in the last {kept}. Use {max_days} or fewer days.",
        )
    found = await db.list_reclaimable_allocations(
        days,
        scope_condition=await sql_condition("ipam_allocation", request, alias="a"),
        group_ids=(await overview_filters(request)).get("group_ids"),
    )
    return {**found, "total": len(found["allocations"]), "days": days, "max_days": max_days}


@router.get("/api/ipam/subnets/{subnet:path}")
@scoped("subnet")
async def ipam_subnet_detail_api(
    request: Request,
    subnet: str,
    group_id: int | None = Query(default=None),
    include_cloud: bool = Query(default=True),
    include_external: bool = Query(default=True),
    vrf: str = Query(default="", max_length=VRF_QUERY_MAX),
):
    """A subnet in one VRF (``vrf``; left out or empty: the global table),
    as the overview lists it once per VRF: its inventory hosts, allocations
    and seen addresses of that VRF only (``db.get_ipam_subnet_detail``),
    reservations and free addresses, with the ``tags`` and
    ``custom_fields`` of the prefix (``subnet`` in ``vrf``) and the device
    ``interfaces`` of that VRF whose address is inside it (at most
    ``SUBNET_INTERFACES_LIMIT``). Each address row says when it was last
    seen live and the holder its lease or cloud resource names (``lease``,
    ``cloud``); its MAC address and switch port only for a caller who has
    MAC Tracking (``mac_visible``). ``cloud_resources``: the cloud networks
    and subnets that hold the range (``include_cloud``; never for a scoped
    caller or in a named VRF)."""
    if group_id is not None and group_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid inventory group id")
    vrf = vrf.strip()
    # A scoped caller reads a subnet (in this VRF) of their scope like anyone
    # else, and any other like one nothing is known of.
    filters = await overview_filters(request)
    filters.pop("prefix_scope", None)
    view = await subnet_scope(request)
    if view is not None and not view.has_subnet(subnet, vrf):
        filters.update(group_ids=frozenset(), allocation_scope=("1 = 0", ()), reservations=False)
    if view is not None:
        # Cloud subnets belong to no inventory group or tenant: a scoped
        # caller reads none, as in the overview (``read_overview``).
        include_cloud = False
    mac_visible = await sees_mac_tracking(request)
    try:
        detail = await db.get_ipam_subnet_detail(
            subnet,
            group_id=group_id,
            include_cloud=include_cloud,
            include_external=include_external,
            mac_details=mac_visible,
            vrf=vrf,
            **filters,
        )
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid subnet") from None
    detail["vrf_name"] = vrf
    detail["mac_visible"] = mac_visible
    detail["prefixes"] = await filter_rows("ipam_prefix", detail.get("prefixes", []), request)
    await attach_custom_data("prefix", [detail], lambda row: _subnet_key({"subnet": row["subnet"], "vrf_name": vrf}))
    detail["interfaces"] = await db.find_interface_addresses_in_subnet(
        subnet, vrf, SUBNET_INTERFACES_LIMIT, host_ids=await readable_host_ids(request)
    )
    # The aggregate (migration 0110) that holds the subnet, with its usage
    # over every subnet IPAM knows (as the Aggregates tab shows it).
    detail["aggregate"] = await db.aggregate_for_subnet(subnet, topology_subnets=await topology_subnets())
    return detail


@router.get("/api/ipam/providers")
@scope_exempt("the IPAM provider catalogue: no host or inventory group data")
async def ipam_providers_api():
    providers = get_ipam_provider_catalog()
    return {"providers": providers, "count": len(providers)}


@router.get("/api/ipam/sources")
@scope_exempt("IPAM sources are shared, admin-managed integrations: no host or inventory group data")
async def ipam_sources_api(
    provider: str | None = Query(default=None),
    enabled_only: bool = Query(default=False),
):
    try:
        if provider and is_collection_fed(provider):
            normalized_provider: str | None = provider.strip().lower()
        else:
            normalized_provider = normalize_ipam_provider(provider) if provider else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported IPAM provider") from None
    rows = await db.list_ipam_sources(provider=normalized_provider, enabled_only=enabled_only)
    return {"sources": [_serialize_source(row) for row in rows], "count": len(rows)}


@router.post("/api/ipam/sources", status_code=201, dependencies=[Depends(admin_session)])
@scoped("admin")
async def create_ipam_source_api(body: IpamSourceCreate, request: Request):
    try:
        provider = normalize_ipam_provider(body.provider)
    except ValueError:
        raise HTTPException(status_code=400, detail="Unsupported IPAM provider") from None
    sync_scope = _checked_sync_scope(provider, body.sync_scope)
    session = _get_session(request) or {}
    source = await db.create_ipam_source(
        provider=provider,
        name=body.name.strip(),
        base_url=body.base_url.strip(),
        auth_type=body.auth_type.strip().lower() or "token",
        auth_config=body.auth_config,
        sync_scope=sync_scope,
        notes=body.notes.strip(),
        enabled=body.enabled,
        push_enabled=body.push_enabled,
        verify_tls=body.verify_tls,
        auto_reconcile=body.auto_reconcile,
        created_by=session.get("user", ""),
    )
    if not source:
        raise HTTPException(status_code=500, detail="Failed to create IPAM source")
    await _audit(
        "ipam",
        "create_source",
        user=session.get("user", ""),
        detail=f"{provider}:{body.name.strip()}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "source": _serialize_source(source)}


@router.put("/api/ipam/sources/{source_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_ipam_source_api(source_id: int, body: IpamSourceUpdate, request: Request):
    existing = await db.get_ipam_source(source_id)
    if not existing:
        raise HTTPException(status_code=404, detail="IPAM source not found")
    updates = body.model_dump(exclude_none=True)
    if is_collection_fed(existing.get("provider")):
        # Its collection finds it by provider and address and fills it: only
        # its name, notes and enabled switch are the administrator's; it is
        # never pushed to or reconciled.
        if str(updates.pop("provider", existing.get("provider")) or "").strip().lower() != existing.get("provider"):
            raise HTTPException(status_code=400, detail="Unsupported IPAM provider")
        fixed = sorted(set(updates) - {"name", "notes", "enabled", "push_enabled", "auto_reconcile"})
        if fixed or updates.get("push_enabled") or updates.get("auto_reconcile"):
            raise HTTPException(
                status_code=400, detail=f"{COLLECTION_FED_MESSAGE}; only name, notes and enabled change"
            )
    if "provider" in updates:
        try:
            updates["provider"] = normalize_ipam_provider(updates["provider"])
        except ValueError:
            raise HTTPException(status_code=400, detail="Unsupported IPAM provider") from None
    if "sync_scope" in updates or "provider" in updates:
        # The scope is read with the provider's keys: check the pair as saved.
        updates["sync_scope"] = _checked_sync_scope(
            updates.get("provider", existing.get("provider")),
            updates.get("sync_scope", existing.get("sync_scope")),
        )
    try:
        # The stored API credentials stay with the address they were entered for.
        refuse_endpoint_secret_reuse(
            existing,
            updates,
            has_stored_secret=any((await db.get_ipam_source_auth_config(source_id)).values()),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    updated = await db.update_ipam_source(source_id, **updates)
    if not updated:
        raise HTTPException(status_code=404, detail="IPAM source not found")
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "update_source",
        user=session.get("user", ""),
        detail=f"source_id={source_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "source": _serialize_source(updated)}


@router.delete("/api/ipam/sources/{source_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def delete_ipam_source_api(source_id: int, request: Request):
    existing = await db.get_ipam_source(source_id)
    if not existing:
        raise HTTPException(status_code=404, detail="IPAM source not found")
    if existing.get("provider") == "plexus":
        raise HTTPException(status_code=400, detail="Cannot delete the built-in Plexus IPAM source")
    deleted = await db.delete_ipam_source(source_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="IPAM source not found")
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "delete_source",
        user=session.get("user", ""),
        detail=f"source_id={source_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.post("/api/ipam/sources/{source_id}/validate", dependencies=[Depends(admin_session)])
@scoped("admin")
async def validate_ipam_source_api(source_id: int):
    source = await db.get_ipam_source(source_id)
    if not source:
        raise HTTPException(status_code=404, detail="IPAM source not found")
    if is_collection_fed(source.get("provider")):
        raise HTTPException(status_code=409, detail=COLLECTION_FED_MESSAGE)
    try:
        auth_config = await db.get_ipam_source_auth_config(source_id)
        snapshot = await collect_ipam_snapshot(source, auth_config)
    except IpamAdapterError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Failed to validate external IPAM source") from None
    return {"ok": True, "summary": snapshot.get("summary") or {}}


@router.post("/api/ipam/sources/{source_id}/sync", dependencies=[Depends(admin_session)])
@scoped("admin")
async def sync_ipam_source_api(source_id: int, request: Request):
    source = await db.get_ipam_source(source_id)
    if not source:
        raise HTTPException(status_code=404, detail="IPAM source not found")
    if is_collection_fed(source.get("provider")):
        # Never contacted and never marked failed: its collection fills it.
        raise HTTPException(status_code=409, detail=COLLECTION_FED_MESSAGE)
    session = _get_session(request) or {}
    try:
        auth_config = await db.get_ipam_source_auth_config(source_id)
        snapshot = await collect_ipam_snapshot(source, auth_config)
        summary = await db.replace_ipam_source_snapshot(
            source_id,
            prefixes=snapshot.get("prefixes") or [],
            allocations=snapshot.get("allocations") or [],
            sync_status="success",
            sync_message=(
                f"Synced {int(snapshot.get('summary', {}).get('prefix_count', 0))} subnets and "
                f"{int(snapshot.get('summary', {}).get('allocation_count', 0))} allocations"
            ),
        )
    except IpamAdapterError as exc:
        await db.set_ipam_source_sync_status(source_id, status="error", message=str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception:
        await db.set_ipam_source_sync_status(source_id, status="error", message="External sync failed")
        raise HTTPException(status_code=502, detail="Failed to sync external IPAM source") from None

    await _audit(
        "ipam",
        "sync_source",
        user=session.get("user", ""),
        detail=f"source_id={source_id}",
        correlation_id=_corr_id(request),
    )
    refreshed = await db.get_ipam_source(source_id)
    return {
        "ok": True,
        "source": _serialize_source(refreshed or source),
        "sync": summary,
        "summary": snapshot.get("summary") or {},
    }


@router.get("/api/ipam/subnets/{subnet:path}/reservations")
@scoped("subnet")
async def ipam_reservations_api(request: Request, subnet: str):
    try:
        rows = await db.list_ipam_reservations(subnet)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid subnet") from None
    view = await subnet_scope(request)
    if view is not None and not view.has_subnet(subnet):
        rows = []
    return {"reservations": rows, "count": len(rows)}


@router.post("/api/ipam/subnets/{subnet:path}/reservations", dependencies=[Depends(admin_session)])
@scoped("admin")
async def create_ipam_reservation_api(subnet: str, body: IpamReservationCreate, request: Request):
    session = _get_session(request) or {}
    try:
        reservation = await db.create_ipam_reservation(
            subnet,
            start_ip=body.start_ip,
            end_ip=body.end_ip or body.start_ip,
            reason=body.reason,
            created_by=session.get("user", ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if not reservation:
        raise HTTPException(status_code=500, detail="Failed to create reservation")
    await _audit(
        "ipam",
        "create_reservation",
        user=session.get("user", ""),
        detail=f"subnet={subnet}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "reservation": reservation}


@router.delete("/api/ipam/reservations/{reservation_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def delete_ipam_reservation_api(reservation_id: int, request: Request):
    deleted = await db.delete_ipam_reservation(reservation_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="IPAM reservation not found")
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "delete_reservation",
        user=session.get("user", ""),
        detail=f"reservation_id={reservation_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.get("/api/ipam/sync-config")
@scope_exempt("the global IPAM sync schedule: no host or inventory group data")
async def get_ipam_sync_config_api():
    return {"config": dict(state.IPAM_SYNC_CONFIG)}


@router.put("/api/ipam/sync-config", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_ipam_sync_config_api(body: IpamSyncConfigUpdate, request: Request):
    # Saved as auth setting "ipam_sync" and loaded at start
    # (``_load_persisted_security_settings``); the loop wakes to apply it.
    cfg = state._sanitize_ipam_sync_config({**state.IPAM_SYNC_CONFIG, **body.model_dump(exclude_none=True)})
    state.IPAM_SYNC_CONFIG = cfg
    await db.set_auth_setting("ipam_sync", cfg)
    wake_ipam_sync()
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "update_sync_config",
        user=session.get("user", ""),
        detail=f"enabled={cfg['enabled']},interval={cfg['interval_seconds']}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "config": cfg}


@router.get("/api/ipam/snapshot-config")
@scope_exempt("the global IPAM snapshot schedule and fill alert thresholds: no host or inventory group data")
async def get_ipam_snapshot_config_api():
    return {"config": dict(state.IPAM_SNAPSHOT_CONFIG)}


@router.put("/api/ipam/snapshot-config", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_ipam_snapshot_config_api(body: IpamSnapshotConfigUpdate, request: Request):
    # Saved as auth setting "ipam_snapshot" and loaded at start
    # (``_load_persisted_security_settings``); the loop wakes to apply it.
    merged = {**state.IPAM_SNAPSHOT_CONFIG, **body.model_dump(exclude_none=True)}
    if int(merged["warning_pct"]) >= int(merged["critical_pct"]):
        message = "The warning threshold must be below the critical threshold."
        raise HTTPException(status_code=400, detail={"message": message, "fields": {"warning_pct": message}})
    cfg = state._sanitize_ipam_snapshot_config(merged)
    state.IPAM_SNAPSHOT_CONFIG = cfg
    await db.set_auth_setting("ipam_snapshot", cfg)
    wake_ipam_snapshots()
    if not (cfg["enabled"] and cfg["alerts_enabled"]):
        # No pass judges the subnets any more: their open alerts resolve.
        await clear_fill_alerts()
    if not cfg["enabled"]:
        await clear_conflict_alerts()
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "update_snapshot_config",
        user=session.get("user", ""),
        detail=(
            f"enabled={cfg['enabled']},interval_hours={cfg['interval_hours']},"
            f"alerts={cfg['alerts_enabled']},warning={cfg['warning_pct']},"
            f"critical={cfg['critical_pct']},forecast_days={cfg['forecast_days']}"
        ),
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "config": cfg}


# ─────────────────────────────────────────────────────────────────────────────
# Plexus-native (local) subnet and allocation management
# ─────────────────────────────────────────────────────────────────────────────


@router.post("/api/ipam/prefixes", status_code=201, dependencies=[Depends(admin_session)])
@scoped("admin")
async def create_ipam_prefix_api(body: IpamPrefixCreate, request: Request):
    """Define a subnet in the built-in Plexus IPAM source."""
    prefix = await define_local_prefix(body)
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "create_prefix",
        user=session.get("user", ""),
        detail=f"subnet={body.subnet}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "prefix": prefix}


async def define_local_prefix(body: IpamPrefixCreate) -> dict:
    """Store a subnet in the built-in Plexus IPAM source (**+ Define
    Subnet**; ``POST /api/ipam/next-prefix`` defines the block it finds
    through here too) and return the prefix row. 400 for a CIDR that does
    not parse, the data validation rules' and the tenant and namespace
    checks' errors, 409 when the namespace and VRF have the subnet already.
    The caller audits."""
    try:
        import ipaddress as _ip

        subnet_key = str(_ip.ip_network(body.subnet, strict=False))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid subnet CIDR") from None
    await enforce_validation_rules(
        "prefix", {"subnet": body.subnet, "vrf": body.vrf, "description": body.description, "notes": body.notes}
    )
    await check_device_values({"tenant_id": body.tenant_id})
    namespace_id = await resolve_prefix_namespace(body.namespace_id, body.vrf)

    builtin = await db.get_or_create_builtin_ipam_source()
    # Unique per namespace and VRF (migration 0110).
    if await db.find_namespace_prefix(namespace_id, body.vrf, subnet_key, builtin["id"]) is not None:
        raise HTTPException(status_code=409, detail="Subnet already defined in this namespace and VRF")
    prefix = await db.create_ipam_prefix(
        source_id=builtin["id"],
        subnet=body.subnet,
        description=body.description,
        vrf=body.vrf,
        notes=body.notes,
        tenant_id=body.tenant_id,
        namespace_id=namespace_id,
        return_existing=False,
    )
    if not prefix:
        raise HTTPException(status_code=409, detail="Subnet already defined")
    return prefix


@router.delete("/api/ipam/prefixes/{prefix_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def delete_ipam_prefix_api(prefix_id: int, request: Request):
    """Remove a locally-defined subnet prefix."""
    deleted = await db.delete_ipam_prefix(prefix_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="IPAM prefix not found")
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "delete_prefix",
        user=session.get("user", ""),
        detail=f"prefix_id={prefix_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.post(
    "/api/ipam/subnets/{subnet:path}/allocations",
    status_code=201,
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def create_ipam_allocation_api(subnet: str, body: IpamAllocationCreate, request: Request):
    """Manually assign an IP address within a subnet, in VRF ``vrf_name``
    ("" the global table; the drill-down sends its own). Its address
    history is kept in that VRF; an address is allocated once per VRF."""
    try:
        import ipaddress as _ip

        net = _ip.ip_network(subnet, strict=False)
        addr = _ip.ip_address(body.address)
        if addr not in net:
            raise HTTPException(status_code=400, detail="Address is not within the specified subnet")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid subnet or IP address") from None
    await enforce_validation_rules(
        "ip_address", {"address": body.address, "hostname": body.hostname, "description": body.description}
    )
    await check_device_values({"tenant_id": body.tenant_id})

    vrf_name = body.vrf_name.strip()
    builtin = await db.get_or_create_builtin_ipam_source()
    session = _get_session(request) or {}
    alloc = await db.create_local_ipam_allocation(
        source_id=builtin["id"],
        subnet=subnet,
        address=body.address,
        hostname=body.hostname,
        description=body.description,
        created_by=session.get("user", ""),
        vrf_name=vrf_name,
        tenant_id=body.tenant_id,
        return_existing=False,
    )
    if not alloc:
        where = f"VRF {vrf_name}" if vrf_name else "the global table"
        raise HTTPException(status_code=409, detail=f"{addr} is already allocated in {where}")
    await _audit(
        "ipam",
        "create_allocation",
        user=session.get("user", ""),
        detail=f"subnet={subnet},address={body.address},vrf={vrf_name}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "allocation": alloc}


@router.patch("/api/ipam/prefixes/{prefix_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_ipam_prefix_api(prefix_id: int, body: IpamPrefixUpdate, request: Request):
    """Set or clear the tenant of a prefix (of any source), and change the
    description, site and VLAN of a Plexus one. An external source's next
    sync would undo those three, so they are refused and nothing is saved."""
    sent = body.model_fields_set
    text: dict[str, str] = {key: getattr(body, key) for key in ("description", "site", "vlan") if key in sent}
    if "tenant_id" in sent:
        await check_device_values({"tenant_id": body.tenant_id})
    if text:
        current = await db.get_ipam_prefix(prefix_id)
        if current is None:
            raise HTTPException(status_code=404, detail="IPAM prefix not found")
        source = await db.get_ipam_source(current["source_id"])
        if source is None or source["provider"] != "plexus":
            name = source["name"] if source else "an external source"
            raise HTTPException(
                status_code=400,
                detail=(
                    f"This subnet comes from {name}, whose next sync would undo the change. "
                    "Change its description, site and VLAN there."
                ),
            )
        if "description" in text:
            await enforce_validation_rules(
                "prefix",
                {"description": text["description"]},
                existing={
                    "subnet": current["subnet"],
                    "vrf": current["vrf"],
                    "description": current["description"] or "",
                    "notes": json.loads(current["metadata_json"] or "{}").get("notes", ""),
                },
            )
    if "tenant_id" in sent and not await db.set_prefix_tenant(prefix_id, body.tenant_id):
        raise HTTPException(status_code=404, detail="IPAM prefix not found")
    if text and await db.update_ipam_prefix(prefix_id, **text) is None:
        raise HTTPException(status_code=404, detail="IPAM prefix not found")
    changed = [f"{key}={value}" for key, value in text.items()]
    if "tenant_id" in sent:
        changed.append(f"tenant_id={body.tenant_id or '-'}")
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "update_prefix" if text else "set_prefix_tenant",
        user=session.get("user", ""),
        detail=",".join([f"prefix_id={prefix_id}", *changed]),
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "prefix": await db.get_ipam_prefix(prefix_id)}


@router.patch("/api/ipam/allocations/{allocation_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_ipam_allocation_api(allocation_id: int, body: IpamAllocationUpdate, request: Request):
    """Set or clear the tenant of an IP allocation (of any source), and change
    the host name and description of a local one. An external source's next
    sync would undo those two, so they are refused and nothing is saved."""
    sent = body.model_fields_set
    text: dict[str, Any] = {key: getattr(body, key) for key in ("hostname", "description") if key in sent}
    if "tenant_id" in sent:
        await check_device_values({"tenant_id": body.tenant_id})
    if text:
        current = await db.get_ipam_allocation(allocation_id)
        if current is None:
            raise HTTPException(status_code=404, detail="IPAM allocation not found")
        if current["provider"] != "plexus":
            raise HTTPException(
                status_code=400,
                detail=(
                    f"This allocation comes from {current['source_name']}, whose next sync would undo the change. "
                    "Change its host name and description there."
                ),
            )
        await enforce_validation_rules(
            "ip_address",
            text,
            existing={
                "address": current["address"],
                "hostname": current["dns_name"] or "",
                "description": current["description"] or "",
            },
        )
    session = _get_session(request) or {}
    if "tenant_id" in sent and not await db.set_allocation_tenant(allocation_id, body.tenant_id):
        raise HTTPException(status_code=404, detail="IPAM allocation not found")
    if text and not await db.update_ipam_allocation(
        allocation_id,
        dns_name=text.get("hostname"),
        description=text.get("description"),
        updated_by=session.get("user", ""),
    ):
        raise HTTPException(status_code=404, detail="IPAM allocation not found")
    changed = [f"{key}={value}" for key, value in text.items()]
    if "tenant_id" in sent:
        changed.append(f"tenant_id={body.tenant_id or '-'}")
    await _audit(
        "ipam",
        "update_allocation" if text else "set_allocation_tenant",
        user=session.get("user", ""),
        detail=",".join([f"allocation_id={allocation_id}", *changed]),
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.delete("/api/ipam/allocations/{allocation_id}", dependencies=[Depends(admin_session)])
@scoped("admin")
async def delete_ipam_allocation_api(allocation_id: int, request: Request):
    """Remove a manually-defined IP allocation."""
    deleted = await db.delete_ipam_allocation(allocation_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="IPAM allocation not found")
    session = _get_session(request) or {}
    await _audit(
        "ipam",
        "delete_allocation",
        user=session.get("user", ""),
        detail=f"allocation_id={allocation_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────────────────
# IPAM bi-directional reconciliation (Phase E)
# ─────────────────────────────────────────────────────────────────────────────


@router.post(
    "/api/ipam/sources/{source_id}/reconcile",
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def reconcile_ipam_source_api(source_id: int, request: Request):
    """Run a reconciliation pass for an external IPAM source."""
    session = _get_session(request) or {}
    user = session.get("user", "")
    try:
        summary = await run_reconciliation(source_id, triggered_by=user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Reconciliation failed") from None
    await _audit(
        "ipam",
        "reconcile_source",
        user=user,
        detail=(f"source_id={source_id},run_id={summary.get('run_id')},drifts={summary.get('diff_count')}"),
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "summary": summary}


@router.get("/api/ipam/reconciliation/runs")
@scope_exempt("reconciliation runs of the shared IPAM sources: counts only, no host or address data")
async def list_reconciliation_runs_api(
    source_id: int | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
):
    runs = await db.list_reconciliation_runs(source_id=source_id, limit=limit)
    return {"runs": runs, "count": len(runs)}


@router.get("/api/ipam/reconciliation/diffs")
@scoped("list")
async def list_reconciliation_diffs_api(
    request: Request,
    source_id: int | None = Query(default=None),
    run_id: int | None = Query(default=None),
    open_only: bool = Query(default=True),
    limit: int = Query(default=500, ge=1, le=2000),
):
    diffs = await db.list_reconciliation_diffs(
        source_id=source_id,
        run_id=run_id,
        open_only=open_only,
        limit=limit,
    )
    view = await subnet_scope(request)
    if view is not None:
        diffs = [d for d in diffs if view.has_address(str(d.get("address") or ""))]
    return {"diffs": diffs, "count": len(diffs)}


@router.post(
    "/api/ipam/reconciliation/diffs/resolve",
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def resolve_reconciliation_diffs_api(body: IpamReconciliationBulkResolve, request: Request):
    """Close many drifts at once, without pushing to the external source.

    Each id is resolved on its own and gets its own result, so one that fails
    leaves the others closed.
    """
    if body.resolution not in BULK_RESOLUTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported resolution; expected one of {sorted(BULK_RESOLUTIONS)}",
        )
    session = _get_session(request) or {}
    user = session.get("user", "")
    results: list[dict] = []
    try:
        for diff_id in dict.fromkeys(body.diff_ids):
            try:
                await reconcile_resolve_diff(diff_id, resolution=body.resolution, resolved_by=user)
            except ValueError as exc:
                results.append({"diff_id": diff_id, "ok": False, "error": str(exc)})
            except Exception:
                LOGGER.exception("IPAM bulk resolve failed for diff_id=%s", diff_id)
                results.append({"diff_id": diff_id, "ok": False, "error": "Could not resolve this drift"})
            else:
                results.append({"diff_id": diff_id, "ok": True})
    finally:
        # Also when the request is cut short: what was closed is on record.
        done = [r["diff_id"] for r in results if r["ok"]]
        await _audit(
            "ipam",
            "reconcile_resolve_bulk",
            user=user,
            detail=(
                f"resolution={body.resolution},resolved={len(done)},failed={len(results) - len(done)},"
                f"diff_ids={' '.join(map(str, done))}"
            ),
            correlation_id=_corr_id(request),
        )
    return {"ok": True, "resolved": len(done), "failed": len(results) - len(done), "results": results}


@router.post(
    "/api/ipam/reconciliation/diffs/{diff_id}/resolve",
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def resolve_reconciliation_diff_api(
    diff_id: int,
    body: IpamReconciliationResolve,
    request: Request,
):
    if body.resolution not in VALID_RESOLUTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported resolution; expected one of {sorted(VALID_RESOLUTIONS)}",
        )
    session = _get_session(request) or {}
    user = session.get("user", "")
    try:
        resolved = await reconcile_resolve_diff(
            diff_id,
            resolution=body.resolution,
            resolved_by=user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    # The drift was closed by someone else during the push: the external
    # source is changed all the same, so the push is audited and reported.
    late = bool(resolved.pop("pushed_after_close", False))
    push_message = resolved.pop("push_message", "")
    detail = f"diff_id={diff_id},resolution={body.resolution},address={resolved.get('address')}"
    if late:
        detail += f",pushed=1,already_closed_as={resolved.get('resolution') or 'removed'}"
    await _audit(
        "ipam",
        "reconcile_resolve",
        user=user,
        detail=detail,
        correlation_id=_corr_id(request),
    )
    if late:
        notice = f"{push_message}. The drift was closed by someone else while the push was under way."
        return {"ok": True, "diff": resolved, "notice": notice}
    return {"ok": True, "diff": resolved}


# ─────────────────────────────────────────────────────────────────────────────
# IPAM-driven provisioning (Phase H) - /api/ipam/allocate
# ─────────────────────────────────────────────────────────────────────────────


@router.post(
    "/api/ipam/allocate",
    status_code=201,
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def allocate_ip_api(body: IpamAllocateRequest, request: Request):
    """Reserve the next available IP in a subnet.

    Creates a pending allocation row that participates in subsequent
    next-IP selection so concurrent calls don't collide. Optionally pushes
    the allocation to enabled external IPAM sources for cross-system visibility
    (push failures do not fail the reservation - call /release to undo).
    """
    try:
        ipaddress.ip_network(body.subnet, strict=False)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid subnet CIDR") from None
    if body.source_id:
        target = await db.get_ipam_source(int(body.source_id))
        if target is not None and is_collection_fed(target.get("provider")):
            # Its next collection would drop the committed allocation.
            raise HTTPException(status_code=400, detail=COLLECTION_FED_MESSAGE)

    session = _get_session(request) or {}
    try:
        pending = await db.allocate_next_ip(
            subnet=body.subnet,
            vrf_name=body.vrf_name,
            hostname=body.hostname,
            description=body.description,
            source_id=body.source_id,
            ttl_seconds=body.ttl_seconds,
            created_by=session.get("user", ""),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    push_summary: dict | None = None
    if body.push and pending.get("address"):
        push_summary = await push_inventory_host_allocation(
            hostname=body.hostname,
            ip_address=pending["address"],
            source_hint="allocate",
        )

    await _audit(
        "ipam",
        "allocate_ip",
        user=session.get("user", ""),
        detail=(
            f"subnet={body.subnet},address={pending.get('address')},vrf={body.vrf_name},pending_id={pending.get('id')}"
        ),
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "allocation": pending, "push": push_summary}


@router.post(
    "/api/ipam/allocate/{allocation_id}/commit",
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def commit_allocation_api(allocation_id: int, request: Request):
    """Promote a pending allocation into the built-in (or original) IPAM source."""
    pending = await db.get_pending_allocation(allocation_id)
    if not pending:
        raise HTTPException(status_code=404, detail="Pending allocation not found")
    # Checked before the state: the retention pass releases an expired hold,
    # and the answer is the same whether it has run yet or not.
    if db.pending_allocation_expired(pending):
        raise HTTPException(
            status_code=409,
            detail=(
                f"The hold on {pending['address']} ran out, so the address may be in use by someone else. "
                "Request a new one."
            ),
        )
    if pending["state"] != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"Allocation is already {pending['state']}",
        )

    session = _get_session(request) or {}
    target_source_id = pending.get("source_id")
    if not target_source_id:
        builtin = await db.get_or_create_builtin_ipam_source()
        target_source_id = builtin["id"]

    alloc = await db.create_local_ipam_allocation(
        source_id=int(target_source_id),
        subnet=pending["subnet"],
        address=pending["address"],
        hostname=pending.get("hostname", ""),
        description=pending.get("description", ""),
        created_by=session.get("user", ""),
        # In the VRF it was handed out in, its history too.
        vrf_name=pending.get("vrf_name", ""),
        return_existing=False,
    )
    if not alloc:
        raise HTTPException(
            status_code=409,
            detail="Address already allocated in target IPAM source",
        )

    updated = await db.update_pending_allocation_state(
        allocation_id, state="committed", source_id=int(target_source_id)
    )
    await _audit(
        "ipam",
        "allocate_commit",
        user=session.get("user", ""),
        detail=(f"pending_id={allocation_id},address={pending['address']},source_id={target_source_id}"),
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "allocation": updated, "ipam_allocation": alloc}


@router.post(
    "/api/ipam/allocate/{allocation_id}/release",
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def release_allocation_api(allocation_id: int, request: Request):
    """Release a pending allocation (rollback). Idempotent on already-released rows."""
    pending = await db.get_pending_allocation(allocation_id)
    if not pending:
        raise HTTPException(status_code=404, detail="Pending allocation not found")
    if pending["state"] == "committed":
        raise HTTPException(
            status_code=409,
            detail="Cannot release a committed allocation; delete the underlying IPAM allocation instead",
        )

    session = _get_session(request) or {}
    updated = await db.update_pending_allocation_state(allocation_id, state="released")
    await _audit(
        "ipam",
        "allocate_release",
        user=session.get("user", ""),
        detail=f"pending_id={allocation_id},address={pending.get('address')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "allocation": updated}


@router.get("/api/ipam/allocate/pending")
@scoped("list")
async def list_pending_allocations_api(
    request: Request,
    state: str | None = Query(default=None),
    include_expired: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=1000),
    subnet: str | None = Query(default=None),
    vrf: str | None = Query(default=None),
):
    """``subnet`` and ``vrf`` (empty: the global table) keep one subnet's
    or VRF's allocations."""
    if subnet is not None:
        try:
            subnet = str(ipaddress.ip_network(subnet.strip(), strict=False))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid subnet CIDR") from None
    view = await subnet_scope(request)
    rows = await db.list_pending_allocations(
        state=state,
        include_expired=include_expired,
        limit=limit,
        subnet=subnet,
        vrf=vrf,
        **({} if view is None else {"subnets": view.subnets}),
    )
    if view is not None:
        rows = [r for r in rows if view.has_subnet(str(r.get("subnet") or ""), str(r.get("vrf_name") or ""))]
    return {"allocations": rows, "count": len(rows)}


# ─────────────────────────────────────────────────────────────────────────────
# Historical IP allocation tracking (Phase I) - /api/ipam/history & utilization
# ─────────────────────────────────────────────────────────────────────────────


def _history_address_param(address: str) -> str:
    """A path address in its canonical form, the form the history keeps
    (``2001:0DB8::1`` is ``2001:db8::1``); 400 when it is no address."""
    try:
        return str(ipaddress.ip_address(address.strip()))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid IP address") from None


# Before /api/ipam/history/{address}/at, which would take /history/host/at.
@router.get("/api/ipam/history/host/{hostname}")
@scoped("list")
async def get_history_for_hostname_api(request: Request, hostname: str, limit: int = Query(default=200, ge=1, le=2000)):
    """All IPs ever associated with a hostname."""
    rows = await db.list_ip_history_for_hostname(hostname, limit=limit)
    view = await subnet_scope(request)
    if view is not None:
        rows = [r for r in rows if view.has_address(str(r.get("address") or ""), str(r.get("vrf_name") or ""))]
    return {"hostname": hostname, "history": rows, "count": len(rows)}


@router.get("/api/ipam/history/{address}")
@scoped("address")
async def get_ip_history_api(
    request: Request,
    address: str,
    vrf: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=1000),
):
    """Return assignment history for an IP (any spelling), newest first."""
    address = _history_address_param(address)
    view = await subnet_scope(request)
    rows = (
        []
        if view is not None and not view.has_address(address, vrf)
        else await db.get_ip_history(address, vrf_name=vrf, limit=limit)
    )
    return {"address": address, "vrf": vrf, "history": rows, "count": len(rows)}


@router.get("/api/ipam/history/{address}/at")
@scoped("address")
async def get_ip_owner_at_api(
    request: Request,
    address: str,
    when: str = Query(..., description="ISO-8601 time; no offset means UTC"),
    vrf: str = Query(default=""),
):
    """Who held this IP at a given time?"""
    address = _history_address_param(address)
    moment = time_param(when, "when")
    view = await subnet_scope(request)
    row = (
        None
        if view is not None and not view.has_address(address, vrf)
        else await db.find_ip_owner_at(address, moment, vrf_name=vrf)
    )
    return {"address": address, "vrf": vrf, "when": when, "owner": row}


@router.get("/api/ipam/utilization")
@scoped("list")
async def list_subnet_utilization_api(
    request: Request,
    subnet: str | None = Query(default=None),
    vrf: str | None = Query(default=None),
    since: str | None = Query(default=None),
    until: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=5000),
) -> dict:
    """Time-series subnet utilization snapshots, newest first. With
    ``subnet``, also its ``forecast`` (of the in-use percent to the critical
    fill threshold, ``netcontrol.ipam_snapshots.forecast_payload``; ``None``
    with too few snapshots) and its open fill ``alert`` (``None``: none), of
    ``vrf`` (none: the global table). ``since`` and ``until`` are ISO 8601
    times (both kept; no offset: UTC)."""
    view = await subnet_scope(request)
    rows = await db.list_subnet_utilization(
        subnet=subnet,
        vrf_name=vrf,
        since=time_param(since, "since") if since else None,
        until=time_param(until, "until") if until else None,
        limit=limit,
        **({} if view is None else {"subnets": view.subnets}),
    )
    if view is not None:
        rows = [r for r in rows if view.has_subnet(str(r.get("subnet") or ""), str(r.get("vrf_name") or ""))]
    result: dict = {"snapshots": rows, "count": len(rows)}
    if subnet:
        result["forecast"], result["alert"] = await _subnet_fill_outlook(subnet, (vrf or "").strip(), view)
    return result


async def _subnet_fill_outlook(subnet: str, vrf: str, view) -> tuple[dict | None, dict | None]:
    """The forecast and the open fill alert of one subnet in a VRF (both
    ``None`` for a subnet that does not parse or the caller may not see)."""
    try:
        cidr = str(ipaddress.ip_network(subnet.strip(), strict=False))
    except ValueError:
        return None, None
    if view is not None and not view.has_subnet(cidr, vrf):
        return None, None
    alerts = await db.list_ipam_subnet_alerts(subnet=cidr, vrf_name=vrf)
    alert = None
    if alerts:
        found = alerts[0]
        alert = {
            "level": found["level"],
            "reason": found["reason"],
            "in_use_pct": found["in_use_pct"],
            "days_to_target": found["days_to_target"],
            "since": found["raised_at"],
        }
    return await subnet_forecast(cidr, vrf), alert


@router.post(
    "/api/ipam/utilization/snapshot",
    status_code=201,
    dependencies=[Depends(admin_session)],
)
@scoped("admin")
async def snapshot_utilization_api(
    request: Request,
    subnet: str | None = Query(default=None),
    vrf: str = Query(default=""),
):
    """Capture a utilization snapshot. If `subnet` omitted, snapshots every known subnet."""
    session = _get_session(request) or {}
    if subnet:
        try:
            ipaddress.ip_network(subnet, strict=False)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid subnet CIDR") from None
        snap = await db.snapshot_subnet_utilization(subnet, vrf_name=vrf)
        if snap is None:
            raise HTTPException(status_code=400, detail="Could not snapshot subnet")
        await _audit(
            "ipam",
            "utilization_snapshot",
            user=session.get("user", ""),
            detail=f"subnet={subnet},vrf={vrf}",
            correlation_id=_corr_id(request),
        )
        return {"ok": True, "snapshot": snap}
    written = await db.snapshot_all_subnet_utilization(await topology_subnets())
    await _audit(
        "ipam",
        "utilization_snapshot_all",
        user=session.get("user", ""),
        detail=f"snapshots_written={written}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "snapshots_written": written}
