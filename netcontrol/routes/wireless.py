"""
wireless.py -- The Wireless view of Monitoring: controllers, access points
and an AP's history (``netcontrol.wireless_health``, docs/monitoring.md
"Wireless access points").

Reads follow the ``monitoring`` feature; forgetting an AP needs
``monitoring`` write access. Object scope: a controller's APs follow the
controller host (``host_record``): a scoped caller sees the APs of the
hosts it can read; the APs of a Meraki organization have no host and are
shown to unrestricted callers only, as the topology availability entities
without a host are. Outside the scope an AP answers 404.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request

from netcontrol import wireless_health as wh
from netcontrol.object_scope import group_filter, readable_host_ids, require_host, scoped
from netcontrol.routes.shared import _audit, _corr_id, _session_user

router = APIRouter()

NOT_FOUND = "Access point not found"
_UPTIME_FMT = "%Y-%m-%d %H:%M:%S"


async def _visible(request: Request, row: dict | None, *, write: bool = False) -> bool:
    if row is None:
        return False
    hosts = await readable_host_ids(request, write=write)
    if hosts is None:
        return True
    return row.get("host_id") is not None and int(row["host_id"]) in hosts


async def _require_ap(request: Request, ap_id: int, *, write: bool = False) -> dict:
    row = await db.get_wireless_ap(ap_id)
    if not await _visible(request, row, write=write):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    assert row is not None
    return row


def _controllers(controller_rows: list[dict], aps: list[dict]) -> list[dict]:
    """One entry per controller host and Meraki organization with APs:
    totals from the AP rows."""
    by_scope: dict[str, list[dict]] = defaultdict(list)
    for ap in aps:
        key = f"host:{ap['host_id']}" if ap.get("host_id") is not None else f"meraki:{ap.get('org_ref')}"
        by_scope[key].append(ap)
    out: list[dict] = []
    for row in controller_rows:
        scope = f"host:{row['host_id']}"
        out.append(
            {
                "key": scope,
                "source": wh.SOURCE_SNMP,
                "host_id": int(row["host_id"]),
                "org_ref": None,
                "name": row.get("hostname") or row.get("ip_address") or str(row["host_id"]),
                "vendor": row.get("vendor") or "",
                "result": row.get("result") or "",
                "message": row.get("message") or "",
                "read_at": row.get("read_at"),
                **wh.totals(by_scope.pop(scope, [])),
            }
        )
    for scope, rows in sorted(by_scope.items()):
        if not scope.startswith("meraki:"):
            continue
        out.append(
            {
                "key": scope,
                "source": wh.SOURCE_MERAKI,
                "host_id": None,
                "org_ref": rows[0].get("org_ref"),
                "name": rows[0].get("controller_name") or "Meraki",
                "vendor": wh.VENDOR_MERAKI,
                "result": wh.RESULT_OK,
                "message": "",
                "read_at": max((r.get("last_seen") or "" for r in rows), default="") or None,
                **wh.totals(rows),
            }
        )
    return out


def _settings_payload() -> dict[str, Any]:
    s = wh.current_settings()
    return {
        "enabled": s.enabled,
        "interval_seconds": s.interval_seconds,
        "util_threshold": s.util_threshold,
        "util_consecutive": s.util_consecutive,
        "clients_threshold": s.clients_threshold,
        "down_summary_min": s.down_summary_min,
    }


@router.get("/api/monitoring/wireless")
@scoped("list")
async def wireless_overview(request: Request):
    """Controllers (hosts that answered the controller tables, and Meraki
    organizations with APs) with their totals, and every AP the caller may
    see."""
    hosts = await readable_host_ids(request)
    if hosts is None:
        aps = await db.list_wireless_aps()
    else:
        aps = await db.list_wireless_aps(host_ids=hosts)
    controllers = await db.list_wireless_controllers()
    if hosts is not None:
        controllers = [c for c in controllers if int(c["host_id"]) in hosts]
    return {
        "controllers": _controllers(controllers, aps),
        "access_points": [wh.ap_payload(a) for a in aps],
        "settings": _settings_payload(),
    }


@router.get("/api/monitoring/wireless/hosts/{host_id}/access-points")
@scoped("host")
async def wireless_host_access_points(request: Request, host_id: int):
    """The APs of one controller host (its device page)."""
    await require_host(request, host_id)
    aps = await db.list_wireless_aps(f"host:{int(host_id)}")
    controller = await db.get_wireless_controller(host_id)
    return {
        "host_id": host_id,
        "controller": controller,
        "access_points": [wh.ap_payload(a) for a in aps],
        "util_threshold": wh.current_settings().util_threshold,
    }


def _uptime(state: dict[str, Any], now: datetime, days: int) -> dict[str, Any]:
    start = now - timedelta(days=days)
    transitions = [(stamp, wh.uptime_state(new)) for stamp, new in state.get("changes") or []]
    return db.topology_uptime(
        wh.uptime_state(str(state.get("initial") or wh.UNKNOWN)),
        transitions,
        window_start=start.strftime(_UPTIME_FMT),
        now=now.strftime(_UPTIME_FMT),
    )


@router.get("/api/monitoring/wireless/access-points/{ap_id}/history")
@scoped("host_record")
async def wireless_ap_history(
    request: Request,
    ap_id: int,
    hours: int = Query(default=24, ge=1, le=24 * 90),
    days: int = Query(default=30, ge=1, le=365),
):
    """An AP's client count and radio samples over ``hours``, and its
    uptime and outages over ``days`` (from its state changes, which are kept
    as long as the SLA rollups)."""
    row = await _require_ap(request, ap_id)
    now = datetime.now(UTC)
    samples = await db.list_wireless_ap_samples(ap_id, now - timedelta(hours=hours))
    history = (await db.list_wireless_ap_transitions([ap_id], now - timedelta(days=days))).get(ap_id, {})
    uptime = _uptime(history, now, days)
    return {
        "access_point": wh.ap_payload(row),
        "hours": hours,
        "days": days,
        "samples": samples,
        "uptime_pct": uptime["uptime_pct"],
        "down_seconds": uptime["down_seconds"],
        "outages": [{"started_at": s, "ended_at": e} for s, e in uptime["outages"]],
    }


def _client_entry(row: dict, ap: dict | None, wired: dict | None) -> dict[str, Any]:
    """A Meraki wireless client with the AP it last used and, when MAC
    tracking learned it on an access port, the wired port. ``signal_dbm`` is
    the vendor-reported signal, ``None`` (unknown) when it gave none.
    ``failures`` is its failed association, authentication and DHCP counts
    at the last collection, ``None`` (unknown, not zero) when not read."""
    return {
        "mac_address": row.get("mac_address") or "",
        "ip_address": row.get("ip_address") or "",
        "ip6_address": row.get("ip6_address") or "",
        "name": row.get("description") or "",
        "manufacturer": row.get("manufacturer") or "",
        "vlan": row.get("vlan") or 0,
        "ssid": row.get("ssid") or "",
        "status": row.get("status") or "",
        "source": "meraki",
        "org_ref": row.get("org_ref"),
        "org_name": row.get("org_name") or "",
        "network_name": row.get("network_name") or "",
        "first_seen": row.get("first_seen") or "",
        "last_seen": row.get("last_seen") or "",
        "ap_serial": row.get("device_serial") or "",
        "ap_name": (ap or {}).get("name") or row.get("device_name") or "",
        "ap_id": (ap or {}).get("id"),
        "ap_state": (ap or {}).get("state"),
        "signal_dbm": row.get("signal_dbm"),
        "failures": json.loads(row["onboarding_failures"]) if row.get("onboarding_failures") else None,
        "wired": wired,
    }


@router.get("/api/monitoring/wireless/clients")
@scoped("list")
async def wireless_clients(
    request: Request,
    query: str = Query(default="", max_length=200),
    limit: int = Query(default=200, ge=1, le=2000),
):
    """Wireless clients (Meraki, by MAC, IP, name, AP name or port; blank
    lists the newest) each with the AP it last associated to and the wired
    port MAC tracking found it on. Meraki clients belong to an organization,
    not a host: a scoped caller sees none."""
    if await readable_host_ids(request) is not None:
        return {"clients": [], "total": 0, "query": query}
    rows = await db.search_meraki_clients(query, limit, wireless_only=True)
    org_refs = {int(r["org_ref"]) for r in rows if r.get("org_ref") is not None}
    aps = await db.list_wireless_aps(org_refs=org_refs) if org_refs else []
    by_serial = {(a.get("org_ref"), a.get("serial")): a for a in aps if a.get("serial")}
    locations = await db.get_mac_endpoint_locations(
        [r.get("mac_address") or "" for r in rows], **await group_filter(request)
    )
    clients = [
        _client_entry(
            r, by_serial.get((r.get("org_ref"), r.get("device_serial"))), locations.get(r.get("mac_address") or "")
        )
        for r in rows
    ]
    return {"clients": clients, "total": len(clients), "query": query}


@router.delete("/api/monitoring/wireless/access-points/{ap_id}")
@scoped("host_record")
async def wireless_ap_forget(request: Request, ap_id: int):
    """Forget an AP (a decommissioned one still listed as down): its row,
    samples and state changes go, and its open alerts resolve. A controller
    that lists it again brings it back."""
    row = await _require_ap(request, ap_id, write=True)
    await db.delete_wireless_ap(ap_id)
    if row.get("host_id") is not None:
        for metric in wh.ALERT_METRICS:
            await db.resolve_monitoring_alerts(
                wh.alert_key(int(row["host_id"]), metric, str(row["ap_key"])), "auto-resolved (AP forgotten)"
            )
    user = _session_user(request)
    await _audit(
        "monitoring",
        "wireless_ap.forgotten",
        user=user,
        detail=f"ap_id={ap_id} scope={row.get('scope_ref')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}
