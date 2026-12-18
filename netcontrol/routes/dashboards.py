"""
dashboards.py -- User-defined dashboards with configurable panels

Object scope: a dashboard is its owner's (panels hold metric queries, run
through the scope-filtered metrics API); the bandwidth and annotation data
endpoints filter by the caller's hosts.
"""

from __future__ import annotations

import logging

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from netcontrol.dashboard_checks import dashboard_checks
from netcontrol.object_scope import (
    HOST_NOT_FOUND,
    group_filter,
    request_scope,
    require_object_host,
    scope_exempt,
    scoped,
)
from netcontrol.routes.shared import _session_user, caller_is_admin, require_owner_or_admin, time_param
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.dashboards")


class DashboardCreate(BaseModel):
    name: str
    description: str = ""
    variables_json: str = "[]"
    layout_json: str = "{}"


class DashboardUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    variables_json: str | None = None
    layout_json: str | None = None


class PanelCreate(BaseModel):
    title: str = ""
    chart_type: str = "line"
    metric_query_json: str = "{}"
    grid_x: int = 0
    grid_y: int = 0
    grid_w: int = 6
    grid_h: int = 4
    options_json: str = "{}"


class PanelUpdate(BaseModel):
    title: str | None = None
    chart_type: str | None = None
    metric_query_json: str | None = None
    grid_x: int | None = None
    grid_y: int | None = None
    grid_w: int | None = None
    grid_h: int | None = None
    options_json: str | None = None


# ── Dashboard CRUD ────────────────────────────────────────────────────────────


@router.get("/api/dashboards")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def list_dashboards_api(request: Request):
    # Non-admin users see only their own dashboards; admins and API-token
    # callers see all. Previously this returned every user's dashboards.
    owner = None
    if not await caller_is_admin(request):
        owner = _session_user(request)
    dashboards = await db.list_dashboards(owner=owner)
    return {"dashboards": dashboards}


@router.post("/api/dashboards", status_code=201)
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def create_dashboard_api(payload: DashboardCreate, request: Request):
    dashboard = await db.create_dashboard(
        name=payload.name,
        description=payload.description,
        # The session user; "" for the API token (admin-only rows).
        owner=_session_user(request),
        layout_json=payload.layout_json,
        variables_json=payload.variables_json,
    )
    LOGGER.info("Dashboard created: %s (id=%s)", payload.name, dashboard.get("id"))
    return dashboard


@router.get("/api/dashboards/{dashboard_id}")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def get_dashboard_api(dashboard_id: int, request: Request):
    dashboard = await db.get_dashboard(dashboard_id)
    if not dashboard:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, dashboard.get("owner"))
    return dashboard


@router.put("/api/dashboards/{dashboard_id}")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def update_dashboard_api(dashboard_id: int, payload: DashboardUpdate, request: Request):
    existing = await db.get_dashboard(dashboard_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, existing.get("owner"))
    updated = await db.update_dashboard(
        dashboard_id,
        name=payload.name,
        description=payload.description,
        variables_json=payload.variables_json,
        layout_json=payload.layout_json,
    )
    return updated


@router.delete("/api/dashboards/{dashboard_id}")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def delete_dashboard_api(dashboard_id: int, request: Request):
    existing = await db.get_dashboard(dashboard_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, existing.get("owner"))
    deleted = await db.delete_dashboard(dashboard_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    return {"status": "deleted"}


# ── Panel CRUD ────────────────────────────────────────────────────────────────


@router.post("/api/dashboards/{dashboard_id}/panels", status_code=201)
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def create_panel_api(dashboard_id: int, payload: PanelCreate, request: Request):
    existing = await db.get_dashboard(dashboard_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, existing.get("owner"))
    panel = await db.create_dashboard_panel(
        dashboard_id=dashboard_id,
        title=payload.title,
        chart_type=payload.chart_type,
        metric_query_json=payload.metric_query_json,
        grid_x=payload.grid_x,
        grid_y=payload.grid_y,
        grid_w=payload.grid_w,
        grid_h=payload.grid_h,
        options_json=payload.options_json,
    )
    return panel


@router.put("/api/dashboards/{dashboard_id}/panels/{panel_id}")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def update_panel_api(dashboard_id: int, panel_id: int, payload: PanelUpdate, request: Request):
    existing = await db.get_dashboard(dashboard_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, existing.get("owner"))
    updated = await db.update_dashboard_panel(
        dashboard_id,
        panel_id,
        title=payload.title,
        chart_type=payload.chart_type,
        metric_query_json=payload.metric_query_json,
        grid_x=payload.grid_x,
        grid_y=payload.grid_y,
        grid_w=payload.grid_w,
        grid_h=payload.grid_h,
        options_json=payload.options_json,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Panel not found")
    return updated


@router.delete("/api/dashboards/{dashboard_id}/panels/{panel_id}")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def delete_panel_api(dashboard_id: int, panel_id: int, request: Request):
    existing = await db.get_dashboard(dashboard_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, existing.get("owner"))
    deleted = await db.delete_dashboard_panel(dashboard_id, panel_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Panel not found")
    return {"status": "deleted"}


# ── Dashboard: checks row ────────────────────────────────────────────────────


@router.get("/api/dashboard/checks")
@scoped("list")
async def dashboard_checks_api(request: Request) -> dict:
    """Counts per state of services, synthetic probes and path tests, SLA
    compliance and software advisories (netcontrol.dashboard_checks): only
    the sections of features the caller holds, within their object scope."""
    return await dashboard_checks(request)


# ── Dashboard: bandwidth trend ───────────────────────────────────────────────

_BW_RANGE_MAP = {
    "1h": ("-1 hours", 720),
    "6h": ("-6 hours", 1500),
    "24h": ("-1 days", 2000),
    "7d": ("-7 days", 3000),
}


@router.get("/api/dashboard/top-interfaces")
@scoped("list")
async def dashboard_top_interfaces_api(
    request: Request,
    range: str = Query(default="6h"),
    limit: int = Query(default=5, ge=1, le=20),
):
    """Top-N interfaces network-wide by peak bandwidth over `range`, with
    their bandwidth time-series so the dashboard can plot one line per
    interface. Picks the busiest (host, if_index) pairs by peak in/out bps,
    then fans out per-interface to fetch the series."""
    cutoff_sql, series_limit = _BW_RANGE_MAP.get(range, _BW_RANGE_MAP["6h"])
    from datetime import UTC, datetime, timedelta

    range_to_delta = {
        "1h": timedelta(hours=1),
        "6h": timedelta(hours=6),
        "24h": timedelta(days=1),
        "7d": timedelta(days=7),
    }
    start_dt = datetime.now(UTC) - range_to_delta.get(range, timedelta(hours=6))
    start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")

    tops = await db.get_top_interfaces_by_bandwidth(start=start_str, limit=limit, **await group_filter(request))

    # Fetch every top interface's series in ONE windowed query instead of the
    # old N+1 (one query_interface_ts per interface). Results come back grouped
    # by (host_id, if_index), already ascending by time for plotting.
    pairs = [(t["host_id"], t["if_index"]) for t in tops]
    series_by_pair = await db.query_interface_ts_multi(pairs, start=start_str, limit_per=series_limit)

    interfaces = []
    for t in tops:
        series = series_by_pair.get((t["host_id"], t["if_index"]), [])
        interfaces.append(
            {
                "host_id": t["host_id"],
                "hostname": t.get("hostname") or "",
                "if_index": t["if_index"],
                "if_name": t.get("if_name") or "",
                "if_speed_mbps": t.get("if_speed_mbps") or 0,
                "peak_bps": t.get("peak_bps") or 0,
                "samples": [
                    {
                        "ts": s.get("sampled_at"),
                        "in_bps": s.get("in_rate_bps"),
                        "out_bps": s.get("out_rate_bps"),
                    }
                    for s in series
                ],
            }
        )

    return {"range": range, "interfaces": interfaces}


# ── Dashboard: interfaces with the most errors ───────────────────────────────

# Hours of each range. The error rates are raw samples (kept 48 hours by
# default), so the ranges stop at a day.
_ERROR_RANGE_HOURS = {"1h": 1, "6h": 6, "24h": 24}


@router.get("/api/dashboard/top-interface-errors")
@scoped("list")
async def dashboard_top_interface_errors_api(
    request: Request,
    range: str = Query(default="6h"),
    limit: int = Query(default=5, ge=1, le=20),
):
    """Top-N interfaces network-wide by average error rate (in plus out
    errors per second) over `range` (1h, 6h or 24h; anything else is 6h).
    Only interfaces with an error in the window are listed."""
    if range not in _ERROR_RANGE_HOURS:
        range = "6h"
    interfaces = await db.get_top_interfaces_by_errors(
        hours=_ERROR_RANGE_HOURS[range], limit=limit, **await group_filter(request)
    )
    return {"range": range, "interfaces": interfaces}


# ── Top list: interfaces by utilization percent ─────────────────────────────

TOP_LIST_LIMIT_MAX = 100


@router.get("/api/dashboard/top-interface-utilization")
@scoped("list")
async def dashboard_top_interface_utilization_api(
    request: Request,
    range: str = Query(default="6h"),
    limit: int = Query(default=10, ge=1, le=TOP_LIST_LIMIT_MAX),
):
    """Top-N interfaces network-wide by average utilization percent over
    `range` (1h, 6h or 24h; anything else is 6h), for the Top lists page.
    Within the caller's inventory groups only."""
    if range not in _ERROR_RANGE_HOURS:
        range = "6h"
    from datetime import UTC, datetime, timedelta

    start = (datetime.now(UTC) - timedelta(hours=_ERROR_RANGE_HOURS[range])).strftime("%Y-%m-%d %H:%M:%S")
    interfaces = await db.get_top_interfaces_by_utilization(start=start, limit=limit, **await group_filter(request))
    return {"range": range, "interfaces": interfaces}


@router.get("/api/dashboard/top-device-loss")
@scoped("list")
async def dashboard_top_device_loss_api(
    request: Request,
    range: str = Query(default="6h"),
    limit: int = Query(default=10, ge=1, le=TOP_LIST_LIMIT_MAX),
):
    """Top-N devices by average packet loss percent over `range` (1h, 6h or
    24h; anything else is 6h), for the Top lists page. A device with no loss
    is left out. Within the caller's inventory groups only."""
    return await _top_devices_by_poll_metric("loss", request, range, limit)


@router.get("/api/dashboard/top-device-response-time")
@scoped("list")
async def dashboard_top_device_response_time_api(
    request: Request,
    range: str = Query(default="6h"),
    limit: int = Query(default=10, ge=1, le=TOP_LIST_LIMIT_MAX),
):
    """Top-N devices by average poll response time (milliseconds) over
    `range` (1h, 6h or 24h; anything else is 6h), for the Top lists page.
    Within the caller's inventory groups only."""
    return await _top_devices_by_poll_metric("response_time", request, range, limit)


async def _top_devices_by_poll_metric(metric: str, request: Request, range: str, limit: int) -> dict:
    if range not in _ERROR_RANGE_HOURS:
        range = "6h"
    from datetime import UTC, datetime, timedelta

    start = (datetime.now(UTC) - timedelta(hours=_ERROR_RANGE_HOURS[range])).strftime("%Y-%m-%d %H:%M:%S")
    devices = await db.get_top_hosts_by_poll_metric(metric, start=start, limit=limit, **await group_filter(request))
    return {"range": range, "devices": devices}


@router.get("/api/dashboard/top-interface-flaps")
@scoped("list")
async def dashboard_top_interface_flaps_api(
    request: Request,
    range: str = Query(default="6h"),
    limit: int = Query(default=10, ge=1, le=TOP_LIST_LIMIT_MAX),
):
    """Top-N interfaces by how often they changed between up and down over
    `range` (1h, 6h or 24h; anything else is 6h), for the Top lists page.
    Within the caller's inventory groups only."""
    range, start = _top_list_window(range)
    interfaces = await db.get_top_flapping_interfaces(start=start, limit=limit, **await group_filter(request))
    return {"range": range, "interfaces": interfaces}


@router.get("/api/dashboard/top-device-alerts")
@scoped("list")
async def dashboard_top_device_alerts_api(
    request: Request,
    range: str = Query(default="6h"),
    limit: int = Query(default=10, ge=1, le=TOP_LIST_LIMIT_MAX),
):
    """Top-N devices by alerts raised over `range` (1h, 6h or 24h; anything
    else is 6h), for the Top lists page. Within the caller's inventory
    groups only."""
    range, start = _top_list_window(range)
    devices = await db.get_top_hosts_by_alert_count(start=start, limit=limit, **await group_filter(request))
    return {"range": range, "devices": devices}


def _top_list_window(range: str) -> tuple[str, str]:
    """(the range to report, the stored UTC start time of its window)."""
    from datetime import UTC, datetime, timedelta

    if range not in _ERROR_RANGE_HOURS:
        range = "6h"
    start = (datetime.now(UTC) - timedelta(hours=_ERROR_RANGE_HOURS[range])).strftime("%Y-%m-%d %H:%M:%S")
    return range, start


# ── Annotations ──────────────────────────────────────────────────────────────


@router.get("/api/annotations")
@scoped("host")
async def get_annotations_api(
    request: Request,
    host_id: int | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    categories: str = Query(default="deployment,config,alert"),
):
    """Deployment, config and alert events from the audit log (of one host
    with ``host_id``). A caller limited to selected inventory groups gets the
    events of one host it may read only: the fleet-wide feed is empty.
    ``start`` and ``end`` are ISO 8601 times (both kept; no offset: UTC);
    400 for anything else."""
    since = time_param(start, "start") if start else None
    until = time_param(end, "end") if end else None
    restricted = (await request_scope(request)).restricted
    if restricted:
        if host_id is None:
            return {"annotations": []}
        await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    cat_list = [c.strip() for c in categories.split(",") if c.strip()]
    annotations = await db.get_annotations_in_range(
        host_id=host_id,
        start=since,
        end=until,
        categories=cat_list,
    )
    if restricted:
        # A caller limited to some groups learns no other host's id or name.
        for annotation in annotations:
            if annotation.get("host_id") != host_id:
                annotation["host_id"] = None
                annotation["hostname"] = None
    return {"annotations": annotations}
