"""
dhcp_pools.py -- DHCP pool utilization: the API (docs/monitoring.md#dhcp-pool-utilization).

Reads only; they follow the ``monitoring`` feature. The pools, their levels
and alerts are kept by ``netcontrol.dhcp_pools`` from the monitoring poll
(Cisco IOS / IOS XE), the Meraki collection and the IPAM DHCP server syncs.

Object scope (model ``host_record``): a pool on an inventory host
(``host_id``) is visible to a scoped caller who can read that host; one
with none (a Meraki appliance not in the inventory, an IPAM DHCP server)
to unrestricted callers only. Outside the read scope a pool answers 404.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request

from netcontrol import dhcp_pools
from netcontrol.object_scope import filter_rows, require_row, scoped

router = APIRouter()

NOT_FOUND = "DHCP pool not found"
SCOPE_MODEL = "host_record"
HOURS_RANGE = (1, 24 * 365)
LEVELS = ("ok", "warning", "critical")


def payload(row: dict) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source": row.get("source") or "",
        "source_label": dhcp_pools.SOURCE_LABELS.get(str(row.get("source") or ""), str(row.get("source") or "")),
        "host_id": row.get("host_id"),
        "hostname": row.get("hostname") or "",
        "dhcp_server_id": row.get("dhcp_server_id"),
        "device_name": row.get("device_name") or "",
        "site": row.get("site") or "",
        "pool_name": row.get("pool_name") or "",
        "subnet": row.get("subnet") or "",
        "address_range": row.get("address_range") or "",
        "vlan": row.get("vlan") or "",
        "size": int(row.get("size") or 0),
        "used": int(row.get("used") or 0),
        "free": int(row.get("free") or 0),
        "utilization_pct": float(row.get("utilization_pct") or 0.0),
        "level": row.get("level") or "ok",
        "level_since": row.get("level_since"),
        "first_seen_at": row.get("first_seen_at"),
        "last_seen_at": row.get("last_seen_at"),
    }


def _thresholds() -> dict[str, Any]:
    t = dhcp_pools.thresholds()
    return {
        "enabled": dhcp_pools.enabled(),
        "warning_pct": t.warning_pct,
        "critical_pct": t.critical_pct,
        "min_free": t.min_free,
        "min_size": t.min_size,
        "hysteresis_pct": t.hysteresis_pct,
    }


@router.get("/api/monitoring/dhcp-pools")
@scoped("list")
async def list_dhcp_pools(
    request: Request,
    host_id: int | None = Query(default=None),
    level: str | None = Query(default=None, max_length=16),
):
    """The pools the caller may read, the most used first."""
    if level is not None and level not in LEVELS:
        raise HTTPException(status_code=400, detail=f"level must be one of {', '.join(LEVELS)}")
    rows = await filter_rows(SCOPE_MODEL, await db.list_dhcp_pools(host_id=host_id), request)
    if level is not None:
        rows = [r for r in rows if r.get("level") == level]
    return {"pools": [payload(r) for r in rows], "thresholds": _thresholds()}


@router.get("/api/monitoring/dhcp-pools/{pool_id}/history")
@scoped("host_record")
async def dhcp_pool_history(request: Request, pool_id: int, hours: int = 168):
    """The size and use of a pool at each read over the last ``hours``."""
    if not HOURS_RANGE[0] <= hours <= HOURS_RANGE[1]:
        raise HTTPException(status_code=400, detail=f"hours must be from {HOURS_RANGE[0]} to {HOURS_RANGE[1]}")
    row = await require_row(request, SCOPE_MODEL, await db.get_dhcp_pool(pool_id), not_found=NOT_FOUND)
    since = datetime.now(UTC) - timedelta(hours=hours)
    samples = await db.list_dhcp_pool_samples(pool_id, since)
    return {
        "pool": payload(row),
        "hours": hours,
        "samples": [
            {
                "at": s["sampled_at"],
                "size": int(s["size"] or 0),
                "used": int(s["used"] or 0),
                "utilization_pct": dhcp_pools.utilization_pct(int(s["size"] or 0), int(s["used"] or 0)),
            }
            for s in samples
        ],
    }
