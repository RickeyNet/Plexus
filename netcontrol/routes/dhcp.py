"""dhcp.py -- DHCP scope/lease integration routes (Phase F).

Provides CRUD for DHCP server configs, manual sync, normalized scope/lease
listings, and correlation against discovered inventory. Servers of a
collection-fed provider (``opnsense``: created by an OPNsense firewall's
topology collection; ``cato``: by a Cato account's) are listed, edited and
deleted like the others but cannot be created or synced here.

Object scope: a DHCP server belongs to no inventory group, tenant or site
(scope model ``dhcp_server``), so a scoped caller sees no server, scope or
lease; every write is admin only.
"""

from __future__ import annotations

import heapq
import ipaddress
from bisect import bisect_right
from typing import Any

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from netcontrol.dhcp_pools import record_server_scopes
from netcontrol.integrations.dhcp_pools import lease_holds_address
from netcontrol.object_scope import (
    ScopeModel,
    filter_rows,
    readable_host_ids,
    register_model,
    request_scope,
    require_row,
    scope_exempt,
    scoped,
    sql_condition,
)
from netcontrol.routes import state
from netcontrol.routes.dhcp_adapters import (
    COLLECTION_FED_SYNC_MESSAGE,
    DhcpAdapterError,
    collect_dhcp_snapshot,
    get_dhcp_provider_catalog,
    is_collection_fed,
    normalize_dhcp_provider,
)
from netcontrol.routes.shared import _audit, _corr_id, _get_session, admin_session
from netcontrol.schedule_wake import ScheduleWake
from netcontrol.secret_fields import refuse_endpoint_secret_reuse

router = APIRouter()

# Scope-exhaustion threshold: alert when free/total drops below this.
SCOPE_EXHAUSTION_PCT = 90.0

# A DHCP server (and its scopes and leases) names no inventory group, tenant
# or site: rows with no key are for unrestricted callers only.
register_model(
    ScopeModel("dhcp_server", {}, not_found="not_found", description="DHCP servers with their scopes and leases")
)


# What ``_dhcp_sync_loop`` (``netcontrol/app.py``) waits on between passes; a
# change of the sync schedule wakes it, so a new interval applies at once.
SYNC_WAKE = ScheduleWake()


def wake_dhcp_sync() -> None:
    """Ask the scheduled sync loop to read its schedule again now."""
    SYNC_WAKE.wake()


async def _visible_server_ids(request: Request) -> set[int] | None:
    """The DHCP servers the caller may read (``None``: every server)."""
    if (await request_scope(request)).unrestricted:
        return None
    rows = await db.list_dhcp_servers()
    visible = await filter_rows("dhcp_server", rows, request)
    if len(visible) == len(rows):
        return None
    return {int(r["id"]) for r in visible}


def _of_servers(rows: list[dict], server_ids: set[int] | None) -> list[dict]:
    if server_ids is None:
        return rows
    return [r for r in rows if r.get("server_id") is not None and int(r["server_id"]) in server_ids]


class DhcpServerCreate(BaseModel):
    provider: str
    name: str
    base_url: str = ""
    auth_type: str = "none"
    auth_config: dict = Field(default_factory=dict)
    notes: str = ""
    enabled: bool = True
    verify_tls: bool = True


class DhcpServerUpdate(BaseModel):
    provider: str | None = None
    name: str | None = None
    base_url: str | None = None
    auth_type: str | None = None
    auth_config: dict | None = None
    notes: str | None = None
    enabled: bool | None = None
    verify_tls: bool | None = None


class DhcpSyncConfigUpdate(BaseModel):
    enabled: bool | None = None
    interval_seconds: int | None = None


def _scope_utilization_pct(scope: dict) -> float:
    total = int(scope.get("total_addresses") or 0)
    used = int(scope.get("used_addresses") or 0)
    if total <= 0:
        return 0.0
    return round((used / total) * 100.0, 2)


def _serialize_scope(row: dict) -> dict:
    pct = _scope_utilization_pct(row)
    return {
        "id": row.get("id"),
        "server_id": row.get("server_id"),
        "external_id": row.get("external_id") or "",
        "subnet": row.get("subnet"),
        "name": row.get("name") or "",
        "range_start": row.get("range_start") or "",
        "range_end": row.get("range_end") or "",
        "total_addresses": int(row.get("total_addresses") or 0),
        "used_addresses": int(row.get("used_addresses") or 0),
        "free_addresses": int(row.get("free_addresses") or 0),
        "utilization_pct": pct,
        "exhausted": pct >= SCOPE_EXHAUSTION_PCT,
        "state": row.get("state") or "",
        "discovered_at": row.get("discovered_at"),
    }


def _serialize_lease(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "server_id": row.get("server_id"),
        "scope_subnet": row.get("scope_subnet") or "",
        "address": row.get("address"),
        "mac_address": row.get("mac_address") or "",
        "hostname": row.get("hostname") or "",
        "client_id": row.get("client_id") or "",
        "state": row.get("state") or "",
        "starts_at": row.get("starts_at"),
        "ends_at": row.get("ends_at"),
        "discovered_at": row.get("discovered_at"),
    }


@router.get("/api/dhcp/providers")
@scope_exempt("the DHCP provider catalogue: no host or inventory group data")
async def list_dhcp_providers_api():
    return {"providers": get_dhcp_provider_catalog()}


@router.get("/api/dhcp/sync-config")
@scope_exempt("the global DHCP sync schedule: no host or inventory group data")
async def get_dhcp_sync_config_api():
    return {"config": dict(state.DHCP_SYNC_CONFIG)}


@router.put("/api/dhcp/sync-config", dependencies=[Depends(admin_session)])
@scoped("admin")
async def update_dhcp_sync_config_api(body: DhcpSyncConfigUpdate, request: Request):
    # Saved as auth setting "dhcp_sync" and loaded at start
    # (``_load_persisted_security_settings``); the loop wakes to apply it.
    cfg = state._sanitize_dhcp_sync_config({**state.DHCP_SYNC_CONFIG, **body.model_dump(exclude_none=True)})
    state.DHCP_SYNC_CONFIG = cfg
    await db.set_auth_setting("dhcp_sync", cfg)
    wake_dhcp_sync()
    session = _get_session(request) or {}
    await _audit(
        "dhcp",
        "update_sync_config",
        user=session.get("user", ""),
        detail=f"enabled={cfg['enabled']} interval_seconds={cfg['interval_seconds']}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "config": cfg}


@router.get("/api/dhcp/servers")
@scoped("list")
async def list_dhcp_servers_api(request: Request):
    rows = await db.list_dhcp_servers()
    return {"servers": await filter_rows("dhcp_server", rows, request)}


@router.post("/api/dhcp/servers")
@scoped("admin")
async def create_dhcp_server_api(
    body: DhcpServerCreate,
    request: Request,
    _admin=Depends(admin_session),
):
    session = _get_session(request)
    try:
        provider = normalize_dhcp_provider(body.provider)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_provider")
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name_required")
    row = await db.create_dhcp_server(
        provider=provider,
        name=name,
        base_url=(body.base_url or "").strip(),
        auth_type=(body.auth_type or "none").strip().lower(),
        auth_config=body.auth_config or {},
        notes=body.notes or "",
        enabled=bool(body.enabled),
        verify_tls=bool(body.verify_tls),
        created_by=(session or {}).get("username", ""),
    )
    if not row:
        raise HTTPException(status_code=500, detail="create_failed")
    await _audit(
        "dhcp",
        "server_create",
        user=(session or {}).get("username", ""),
        detail=f"id={row['id']} provider={provider} name={name}",
        correlation_id=_corr_id(request),
    )
    return row


@router.get("/api/dhcp/servers/{server_id}")
@scoped("object")
async def get_dhcp_server_api(server_id: int, request: Request):
    row = await db.get_dhcp_server(server_id)
    if not row:
        raise HTTPException(status_code=404, detail="not_found")
    return await require_row(request, "dhcp_server", row)


@router.patch("/api/dhcp/servers/{server_id}")
@scoped("admin")
async def update_dhcp_server_api(
    server_id: int,
    body: DhcpServerUpdate,
    request: Request,
    _admin=Depends(admin_session),
):
    existing = await db.get_dhcp_server(server_id)
    if not existing:
        raise HTTPException(status_code=404, detail="not_found")
    session = _get_session(request)
    update_kwargs = body.model_dump(exclude_unset=True)
    if is_collection_fed(existing.get("provider")) and "provider" in update_kwargs:
        # Its provider is fixed: the collection that feeds it finds it by it.
        if str(update_kwargs.pop("provider") or "").strip().lower() != existing.get("provider"):
            raise HTTPException(status_code=400, detail="invalid_provider")
    if "provider" in update_kwargs:
        try:
            update_kwargs["provider"] = normalize_dhcp_provider(update_kwargs["provider"])
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid_provider")
    try:
        # The stored API credentials stay with the address they were entered for.
        refuse_endpoint_secret_reuse(
            existing,
            update_kwargs,
            has_stored_secret=any((await db.get_dhcp_server_auth_config(server_id)).values()),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    row = await db.update_dhcp_server(server_id, **update_kwargs)
    await _audit(
        "dhcp",
        "server_update",
        user=(session or {}).get("username", ""),
        detail=f"id={server_id} fields={list(update_kwargs.keys())}",
        correlation_id=_corr_id(request),
    )
    return row


@router.delete("/api/dhcp/servers/{server_id}")
@scoped("admin")
async def delete_dhcp_server_api(
    server_id: int,
    request: Request,
    _admin=Depends(admin_session),
):
    existing = await db.get_dhcp_server(server_id)
    if not existing:
        raise HTTPException(status_code=404, detail="not_found")
    ok = await db.delete_dhcp_server(server_id)
    if not ok:
        raise HTTPException(status_code=500, detail="delete_failed")
    session = _get_session(request)
    await _audit(
        "dhcp",
        "server_delete",
        user=(session or {}).get("username", ""),
        detail=f"id={server_id} provider={existing.get('provider')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


async def sync_dhcp_server(server_id: int, *, triggered_by: str = "manual") -> dict:
    """Pull a fresh scope/lease snapshot for a single server."""
    server = await db.get_dhcp_server(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="not_found")
    if is_collection_fed(server.get("provider")):
        raise HTTPException(status_code=409, detail=COLLECTION_FED_SYNC_MESSAGE)
    auth_config = await db.get_dhcp_server_auth_config(server_id)
    try:
        snapshot = await collect_dhcp_snapshot(server, auth_config)
    except DhcpAdapterError as exc:
        await db.set_dhcp_server_sync_status(server_id, status="error", message=str(exc))
        raise HTTPException(status_code=502, detail=f"adapter_error: {exc}") from exc
    summary = snapshot.get("summary") or {}
    message = (
        f"{triggered_by}: {int(summary.get('scope_count', 0))} scopes, {int(summary.get('lease_count', 0))} leases"
    )
    await db.replace_dhcp_server_snapshot(
        server_id,
        scopes=snapshot.get("scopes") or [],
        leases=snapshot.get("leases") or [],
        sync_status="success",
        sync_message=message,
    )
    # The scopes as DHCP pools: utilization history and exhaustion alerts.
    await record_server_scopes(server_id)
    return {"summary": summary, "message": message}


@router.post("/api/dhcp/servers/{server_id}/sync")
@scoped("admin")
async def sync_dhcp_server_api(
    server_id: int,
    request: Request,
    _admin=Depends(admin_session),
):
    session = _get_session(request)
    result = await sync_dhcp_server(server_id, triggered_by="manual")
    await _audit(
        "dhcp",
        "server_sync",
        user=(session or {}).get("username", ""),
        detail=f"id={server_id} {result.get('message', '')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, **result}


@router.get("/api/dhcp/scopes")
@scoped("list")
async def list_dhcp_scopes_api(
    request: Request,
    server_id: int | None = Query(default=None),
    only_exhausted: bool = Query(default=False),
):
    rows = _of_servers(await db.list_dhcp_scopes(server_id=server_id), await _visible_server_ids(request))
    scopes = [_serialize_scope(r) for r in rows]
    if only_exhausted:
        scopes = [s for s in scopes if s["exhausted"]]
    return {"scopes": scopes}


@router.get("/api/dhcp/leases")
@scoped("list")
async def list_dhcp_leases_api(
    request: Request,
    server_id: int | None = Query(default=None),
    scope_subnet: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=5000),
    q: str | None = Query(default=None, max_length=255),
    offset: int = Query(default=0, ge=0, le=2_147_483_647),
) -> dict:
    """One page of leases by address, and ``total``, how many match.

    ``q`` is a part of an address, MAC (any common format) or host name.
    """
    visible = await _visible_server_ids(request)
    rows = await db.list_dhcp_leases(server_id, scope_subnet, limit, q=q, offset=offset, server_ids=visible)
    total = await db.count_dhcp_leases(server_id, scope_subnet, q=q, server_ids=visible)
    return {"leases": [_serialize_lease(r) for r in rows], "total": total}


def _normalize_ip_for_match(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        if "/" in raw:
            return str(ipaddress.ip_interface(raw).ip)
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return ""


async def _readable_records(scope_or_request: Any, *, thin: bool) -> tuple[list[dict], dict, list[dict]]:
    """The records with an address that the caller may read: inventory hosts
    (``thin``: only id, name and address), their interface addresses by host
    id, and IPAM allocations."""
    host_ids = await readable_host_ids(scope_or_request)
    hosts = await db.get_all_hosts(host_ids=host_ids, thin=thin)
    addresses = await db.get_interface_addresses_for_hosts(h["id"] for h in hosts)
    allocations = await db.list_ipam_allocation_records(
        scope_condition=await sql_condition("ipam_allocation", scope_or_request, alias="a")
    )
    return hosts, addresses, allocations


async def _correlate_leases_to_inventory(leases: list[dict], scope_or_request: Any) -> dict:
    """Split leases into known (Plexus records the address) and unknown.

    ``matched_by`` names each kind of record with the address: ``inventory``
    (a host's address), ``interface`` (a device interface address) and
    ``ipam`` (an IPAM allocation), in that order. ``inventory_hostname`` is
    the device of the first two. Leases have no VRF, so any VRF matches.
    Only records the caller may read are matched.
    """
    hosts, addresses, allocations = await _readable_records(scope_or_request, thin=True)
    host_by_ip: dict[str, str] = {}
    for h in hosts:
        ip = _normalize_ip_for_match(str(h.get("ip_address") or ""))
        if ip:
            host_by_ip[ip] = str(h.get("hostname") or "")
    interface_by_ip: dict[str, str] = {}
    for h in hosts:
        for row in addresses.get(int(h["id"]), []):
            ip = _normalize_ip_for_match(str(row.get("address") or ""))
            if ip:
                interface_by_ip.setdefault(ip, str(h.get("hostname") or ""))
    allocated = {_normalize_ip_for_match(str(a.get("address") or "")) for a in allocations}

    known: list[dict] = []
    unknown: list[dict] = []
    for lease in leases:
        addr = _normalize_ip_for_match(str(lease.get("address") or ""))
        matched_by: list[str] = []
        if addr:
            if addr in host_by_ip:
                matched_by.append("inventory")
            if addr in interface_by_ip:
                matched_by.append("interface")
            if addr in allocated:
                matched_by.append("ipam")
        entry = {
            **_serialize_lease(lease),
            "inventory_hostname": host_by_ip.get(addr) or interface_by_ip.get(addr, ""),
            "matched_by": matched_by,
        }
        (known if matched_by else unknown).append(entry)
    return {"known": known, "unknown": unknown}


@router.get("/api/dhcp/correlation")
@scoped("list")
async def dhcp_correlation_api(
    request: Request,
    server_id: int | None = Query(default=None),
    limit: int = Query(default=1000, ge=1, le=5000),
):
    """Cross-reference DHCP leases against the addresses Plexus records.

    Returns leases split into ``known`` (a device, device interface or IPAM
    allocation has the address) and ``unknown`` (none has it: potential rogue
    devices). ``totals`` counts every lease; ``limit`` caps each list.
    """
    visible = await _visible_server_ids(request)
    rows = await db.list_dhcp_leases(server_id=server_id, limit=None, server_ids=visible)
    classified = await _correlate_leases_to_inventory(rows, request) if rows else {"known": [], "unknown": []}
    return {
        "totals": {name: len(entries) for name, entries in classified.items()},
        **{name: entries[:limit] for name, entries in classified.items()},
    }


def _address_key(value: Any) -> tuple[int, int] | None:
    """(IP version, number) of the address ``value`` names, to sort and compare by."""
    ip = _normalize_ip_for_match(str(value or ""))
    if not ip:
        return None
    addr = ipaddress.ip_address(ip)
    return addr.version, int(addr)


def _address_range(first: Any, last: Any) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """The keys of an inclusive range; ``None`` when it is blank or invalid."""
    start, end = _address_key(first), _address_key(last)
    if start is None or end is None or start[0] != end[0] or start > end:
        return None
    return start, end


def _merged_ranges(ranges: list[tuple]) -> list[tuple]:
    """``ranges`` sorted, with overlapping ones joined."""
    merged: list[tuple] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


async def _fixed_address_records(scope_or_request: Any) -> list[tuple[tuple[int, int], dict]]:
    """(address key, record) for every global table record the caller may
    read, by address. A record in a VRF is left out: a scope names none."""
    hosts, addresses, allocations = await _readable_records(scope_or_request, thin=False)
    records: list[dict] = []
    for h in hosts:
        host = {"host_id": h["id"], "hostname": h.get("hostname") or ""}
        records.append({"kind": "inventory", "address": h.get("ip_address"), "vrf_name": h.get("vrf_name"), **host})
        records.extend(
            {
                "kind": "interface",
                "address": row.get("address"),
                "vrf_name": row.get("vrf_name"),
                "interface": row.get("interface") or "",
                **host,
            }
            for row in addresses.get(int(h["id"]), [])
        )
    records.extend(
        {
            "kind": "ipam",
            "address": a.get("address"),
            "vrf_name": a.get("vrf_name"),
            "allocation_id": a.get("id"),
            "hostname": a.get("dns_name") or "",
            "status": a.get("status") or "",
            "description": a.get("description") or "",
            "source_id": a.get("source_id"),
            "source_name": a.get("source_name") or "",
            "provider": a.get("provider") or "",
        }
        for a in allocations
    )
    keyed: list[tuple[tuple[int, int], dict]] = []
    for record in records:
        key = _address_key(record.pop("address"))
        if key is not None and not str(record.pop("vrf_name") or "").strip():
            keyed.append((key, record))
    keyed.sort(key=lambda item: item[0])
    return keyed


@router.get("/api/dhcp/range-conflicts")
@scoped("list")
async def dhcp_range_conflicts_api(request: Request) -> dict:
    """Fixed addresses inside the dynamic range of a DHCP scope, by address.

    Each entry pairs a record (inventory host, device interface or IPAM
    allocation) with one scope whose range holds its address, that scope's
    server, and the lease that server has on the address now, if any. Only
    enabled servers that are synced count (a collection-fed server's scopes
    are VPN pools and site ranges). Records in a VRF and addresses inside a
    reserved range are left out.
    """
    visible = await _visible_server_ids(request)
    servers = {
        int(s["id"]): s
        for s in _of_servers(
            [{**s, "server_id": s["id"]} for s in await db.list_dhcp_servers(enabled_only=True)], visible
        )
        if not is_collection_fed(s.get("provider"))
    }
    scopes: list[tuple[tuple, tuple, dict]] = []
    for row in await db.list_dhcp_scopes():
        bounds = _address_range(row.get("range_start"), row.get("range_end"))
        if bounds and int(row["server_id"]) in servers:
            scopes.append((*bounds, row))
    if not scopes:
        return {"conflicts": [], "total": 0}
    scopes.sort(key=lambda item: item[0])
    reserved = _merged_ranges(
        [
            bounds
            for r in await db.list_ipam_reservations()
            if (bounds := _address_range(r.get("start_ip"), r.get("end_ip")))
        ]
    )
    reserved_starts = [start for start, _end in reserved]

    # One pass over both sorted lists: ``open_scopes`` holds the ranges that
    # have started, the one ending first on top.
    found: list[tuple[tuple[int, int], dict, dict]] = []
    open_scopes: list[tuple[tuple[int, int], int, dict]] = []
    started = 0
    for key, record in await _fixed_address_records(request):
        while started < len(scopes) and scopes[started][0] <= key:
            heapq.heappush(open_scopes, (scopes[started][1], started, scopes[started][2]))
            started += 1
        while open_scopes and open_scopes[0][0] < key:
            heapq.heappop(open_scopes)
        if not open_scopes:
            continue
        at = bisect_right(reserved_starts, key) - 1
        if at >= 0 and key <= reserved[at][1]:
            continue
        found.extend((key, record, scope) for _end, _i, scope in sorted(open_scopes, key=lambda item: item[1]))

    leases: dict[tuple[int, tuple[int, int]], dict] = {}
    if found:
        for lease in await db.list_dhcp_leases(limit=None, server_ids=set(servers)):
            leased = _address_key(lease.get("address"))
            if leased is not None and lease_holds_address(lease.get("state")):
                leases[(int(lease["server_id"]), leased)] = lease
    conflicts = []
    for key, record, scope in found:
        server = servers[int(scope["server_id"])]
        current = leases.get((int(scope["server_id"]), key))
        conflicts.append(
            {
                "address": str((ipaddress.IPv4Address if key[0] == 4 else ipaddress.IPv6Address)(key[1])),
                "record": record,
                "scope": _serialize_scope(scope),
                "server": {"id": server["id"], "name": server["name"], "provider": server["provider"]},
                "lease": _serialize_lease(current) if current else None,
            }
        )
    return {"conflicts": conflicts, "total": len(conflicts)}


@router.get("/api/dhcp/exhaustion")
@scoped("list")
async def dhcp_exhaustion_api(request: Request):
    """List scopes whose utilization meets or exceeds the exhaustion threshold."""
    rows = _of_servers(await db.list_dhcp_scopes(), await _visible_server_ids(request))
    scopes = [_serialize_scope(r) for r in rows]
    exhausted = [s for s in scopes if s["exhausted"]]
    near = [s for s in scopes if not s["exhausted"] and s["utilization_pct"] >= (SCOPE_EXHAUSTION_PCT - 10.0)]
    return {
        "threshold_pct": SCOPE_EXHAUSTION_PCT,
        "exhausted": exhausted,
        "near_exhaustion": near,
    }
