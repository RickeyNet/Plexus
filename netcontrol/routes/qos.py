"""
qos.py -- QoS policy monitoring API: the newest class statistics of a host,
one class's history, and the classes dropping the most across the fleet
(netcontrol/qos_health.py reads them in the monitoring poll).

Reads only, behind the ``monitoring`` feature. Object scope: the host
endpoints follow the host (outside the caller's read scope: 404); the
fleet view lists only the hosts the caller may read.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request

from netcontrol import qos_health
from netcontrol.object_scope import HOST_NOT_FOUND, readable_host_ids, require_object_host, scoped
from netcontrol.routes.metrics_engine import (
    _HOURLY_ROLLUP_SPAN,
    _RAW_SAMPLE_SPAN,
    _WINDOW_AGE_SLACK,
)
from netcontrol.routes.shared import custom_window

router = APIRouter()

RANGES: dict[str, timedelta] = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
    "365d": timedelta(days=365),
}
HISTORY_METRICS = qos_health.CLASS_METRICS
MAX_TOP = 100


async def _require_host(request: Request, host_id: int) -> dict:
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    host = await db.get_host(host_id)
    if host is None:
        raise HTTPException(status_code=404, detail=HOST_NOT_FOUND)
    return host


def _applies(host: dict) -> bool:
    return str(host.get("device_type") or "").strip().lower() in qos_health.QOS_DEVICE_TYPES


@router.get("/api/monitoring/hosts/{host_id}/qos")
@scoped("host")
async def get_host_qos(host_id: int, request: Request) -> dict:
    """The host's newest QoS read: one row per class of every service
    policy, with its rates and alert state."""
    host = await _require_host(request, host_id)
    conf = qos_health.settings()
    out: dict[str, Any] = {
        "host_id": host_id,
        "applies": _applies(host),
        "enabled": conf.enabled,
        "interval_seconds": int(conf.interval_seconds),
        "read_at": None,
        "class_count": 0,
        "truncated": 0,
        "classes": [],
    }
    snap = await db.get_qos_snapshot(host_id) if out["applies"] else None
    if snap:
        detail = snap.get("detail") or {}
        out.update(
            read_at=snap.get("read_at"),
            class_count=int(detail.get("class_count") or 0),
            truncated=int(detail.get("truncated") or 0),
            classes=list(detail.get("classes") or []),
        )
    return out


def _source(span: timedelta) -> str:
    if span <= _RAW_SAMPLE_SPAN:
        return "raw"
    return "hourly" if span <= _HOURLY_ROLLUP_SPAN else "daily"


@router.get("/api/monitoring/hosts/{host_id}/qos/history")
@scoped("host")
async def get_host_qos_history(
    host_id: int,
    request: Request,
    if_name: str = Query(default="", max_length=256),
    direction: str = Query(default=""),
    policy: str = Query(default="", max_length=256),
    class_name: str = Query(default="", alias="class", max_length=256),
    parent: str = Query(default="", max_length=520),
    range: str = Query(default="24h"),
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
) -> dict:
    """One class's series (``qos_health.CLASS_METRICS``) over ``range``: the
    raw samples up to 48 hours, the hourly rollups up to 30 days, the daily
    ones beyond. ``start`` and ``end`` (ISO 8601) replace ``range``; the
    source is then chosen by how long ago the window starts. The query is checked after the host (a host outside the
    caller's scope is 404 whatever the query); a class not named, or one
    with no samples, has empty series."""
    await _require_host(request, host_id)
    if direction and direction not in qos_health.DIRECTIONS.values():
        raise HTTPException(status_code=400, detail="direction must be input or output")
    window = custom_window(start, end)
    if window is None:
        span = RANGES.get(range)
        if span is None:
            raise HTTPException(status_code=400, detail=f"Invalid range - use one of: {', '.join(RANGES)}")
        source = _source(span)
    else:
        range = "custom"
        span = window[1] - window[0]
        source = _source(datetime.now(UTC) - window[0] - _WINDOW_AGE_SLACK)
    labels = qos_health.series_labels(if_name, direction, policy, class_name, parent)
    rows = await db.query_qos_class_series(
        host_id, labels, HISTORY_METRICS, int(span.total_seconds()), source, window=window
    )
    series: dict[str, list[list[Any]]] = {metric: [] for metric in HISTORY_METRICS}
    for row in rows:
        series.setdefault(str(row["metric_name"]), []).append([str(row["at"]), float(row["value"])])
    return {"host_id": host_id, "range": range, "source": source, "labels": labels, "series": series}


@router.get("/api/monitoring/qos/top-drops")
@scoped("list")
async def get_qos_top_drops(
    request: Request,
    limit: int = Query(default=20, ge=1, le=MAX_TOP),
    group_id: int | None = Query(default=None),
) -> dict:
    """The classes dropping the most bits per second at their host's newest
    QoS read, across the hosts the caller may read (and ``group_id``'s)."""
    allowed = await readable_host_ids(request)
    host_ids: set[int] | None = None if allowed is None else set(allowed)
    if group_id is not None:
        in_group = {int(h["id"]) for h in await db.get_hosts_for_group(group_id)}
        host_ids = in_group if host_ids is None else host_ids & in_group
    snapshots = await db.list_qos_snapshots(host_ids)
    return {"classes": qos_health.top_dropping(snapshots, limit)}
