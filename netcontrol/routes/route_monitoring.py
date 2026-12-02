"""
route_monitoring.py -- Route table monitoring API (``netcontrol.route_monitor``,
docs/monitoring.md "Route table monitoring"): a host's current route table,
its per-prefix change history, the diff between two times, and the watched
prefixes of a host or an inventory group.

Reads follow the ``monitoring`` feature; changing the watches needs
``monitoring`` write access. Object scope: the host endpoints follow the
host, the group endpoints the group (outside the caller's read scope: 404;
a watch change needs write access to the host's or the group's group: 403).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, Body, HTTPException, Query, Request

from netcontrol import route_monitor
from netcontrol.object_scope import require_group, require_host, scoped
from netcontrol.routes.maintenance_windows import _parse_iso
from netcontrol.routes.shared import _audit, _corr_id, _session_user

router = APIRouter()

MAX_HISTORY = 2000
MAX_TABLE_ROWS = 5000
# The longest window a diff reads (the history is kept for the monitoring
# retention, at most 365 days).
MAX_DIFF_DAYS = 366


def _time(value: str, name: str) -> datetime | None:
    if not value:
        return None
    try:
        return _parse_iso(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{name} must be an ISO 8601 time") from None


def _clean_prefix_query(prefix: str) -> str:
    if not prefix:
        return ""
    try:
        return route_monitor.clean_prefix(prefix)
    except ValueError:
        raise HTTPException(status_code=400, detail="prefix must be a prefix such as 192.0.2.0/24") from None


def _watch_payload(row: dict) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "scope": "host" if row.get("host_id") is not None else "group",
        "prefix": row.get("prefix") or "",
        "vrf": row.get("vrf") or "",
        "expected_next_hop": row.get("expected_next_hop") or "",
        "note": row.get("note") or "",
        "created_by": row.get("created_by") or "",
        "created_at": row.get("created_at"),
    }


@router.get("/api/monitoring/hosts/{host_id}/routes")
@scoped("host")
async def get_host_routes(
    host_id: int,
    request: Request,
    q: str = Query(default="", max_length=128),
    limit: int = Query(default=MAX_TABLE_ROWS, ge=1, le=MAX_TABLE_ROWS),
) -> dict:
    """The host's current route table (its newest capture, parsed), one row
    per VRF and prefix, with the watched ones marked."""
    host = await require_host(request, host_id)
    snapshot = await db.get_latest_route_snapshot(host_id)
    watches = route_monitor.watched(await db.list_route_watches_for_host(host_id, host.get("group_id")))
    out: dict[str, Any] = {
        "host_id": host_id,
        "applies": route_monitor.applies(host.get("device_type")),
        "enabled": route_monitor.settings().enabled,
        "captured_at": None,
        "route_count": None,
        "parsed": False,
        "complete": True,
        "total": 0,
        "truncated": False,
        "routes": [],
    }
    if not snapshot:
        return out
    out.update(captured_at=snapshot.get("captured_at"), route_count=snapshot.get("route_count"))
    table = route_monitor.read_table(str(snapshot.get("routes_text") or ""), host.get("device_type"))
    if table is None:
        return out
    out.update(parsed=True, complete=table.complete, **route_monitor.table_payload(table, watches, q, limit))
    return out


@router.get("/api/monitoring/hosts/{host_id}/routes/history")
@scoped("host")
async def get_host_route_history(
    host_id: int,
    request: Request,
    prefix: str = Query(default="", max_length=64),
    since: str = Query(default="", max_length=40),
    until: str = Query(default="", max_length=40),
    limit: int = Query(default=500, ge=1, le=MAX_HISTORY),
) -> dict:
    """The host's route changes, newest first: of one prefix (any VRF) and
    in ``since`` .. ``until`` (ISO 8601) when given."""
    await require_host(request, host_id)
    rows = await db.list_route_changes(
        host_id,
        prefix=_clean_prefix_query(prefix),
        since=_time(since, "since"),
        until=_time(until, "until"),
        limit=limit,
    )
    return {"host_id": host_id, "changes": [route_monitor.change_payload(r) for r in rows], "limit": limit}


@router.get("/api/monitoring/hosts/{host_id}/routes/diff")
@scoped("host")
async def get_host_route_diff(
    host_id: int,
    request: Request,
    since: str = Query(default="", max_length=40),
    until: str = Query(default="", max_length=40),
) -> dict:
    """The net change of each prefix between two times (``until``: now,
    ``since``: a day before it): the route before its first change in the
    window against the route after its last; a prefix back where it started
    is left out."""
    await require_host(request, host_id)
    end = _time(until, "until") or datetime.now(UTC)
    start = _time(since, "since") or end - timedelta(days=1)
    if start >= end:
        raise HTTPException(status_code=400, detail="since must be before until")
    if end - start > timedelta(days=MAX_DIFF_DAYS):
        raise HTTPException(status_code=400, detail=f"The window is at most {MAX_DIFF_DAYS} days")
    rows = await db.list_route_changes_between(host_id, start, end)
    return {
        "host_id": host_id,
        "since": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "until": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "changes_read": len(rows),
        "diff": route_monitor.net_diff(rows),
    }


async def _host_watches_payload(host: dict) -> dict[str, Any]:
    host_id = int(host["id"])
    group_id = host.get("group_id")
    own = await db.list_route_watches(host_id=host_id)
    group_rows = await db.list_route_watches(group_id=int(group_id)) if group_id is not None else []
    return {
        "host_id": host_id,
        "group_id": group_id,
        "watches": [_watch_payload(r) for r in own],
        "group_watches": [_watch_payload(r) for r in group_rows],
        "default_route_alert": route_monitor.settings().default_lost,
    }


def _body_watches(body: Any) -> list[dict[str, str]]:
    if not isinstance(body, dict) or "watches" not in body:
        raise HTTPException(status_code=400, detail='The body must be {"watches": [...]}')
    try:
        return route_monitor.clean_watches(body["watches"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/api/monitoring/hosts/{host_id}/route-watches")
@scoped("host")
async def get_host_route_watches(host_id: int, request: Request) -> dict:
    """The prefixes watched on a host: its own and its group's."""
    host = await require_host(request, host_id)
    return await _host_watches_payload(host)


@router.put("/api/monitoring/hosts/{host_id}/route-watches")
@scoped("host")
async def put_host_route_watches(host_id: int, request: Request, body: Any = Body(default=None)) -> dict:
    """Replace the prefixes watched on a host; the watch rules run on its
    newest table at once."""
    host = await require_host(request, host_id, write=True)
    watches = _body_watches(body)
    user = _session_user(request)
    count = await db.replace_route_watches(watches, host_id=host_id, created_by=user)
    await route_monitor.recheck_watches(host)
    await _audit(
        "monitoring",
        "route_watches.updated",
        user=user,
        detail=f"host_id={host_id} count={count}",
        correlation_id=_corr_id(request),
    )
    return await _host_watches_payload(host)


@router.get("/api/monitoring/groups/{group_id}/route-watches")
@scoped("group")
async def get_group_route_watches(group_id: int, request: Request) -> dict:
    """The prefixes watched on every host of an inventory group."""
    await require_group(request, group_id)
    rows = await db.list_route_watches(group_id=group_id)
    return {"group_id": group_id, "watches": [_watch_payload(r) for r in rows]}


@router.put("/api/monitoring/groups/{group_id}/route-watches")
@scoped("group")
async def put_group_route_watches(group_id: int, request: Request, body: Any = Body(default=None)) -> dict:
    """Replace the prefixes watched on every host of a group; the watch
    rules run on each host's newest table at once."""
    await require_group(request, group_id, write=True)
    watches = _body_watches(body)
    user = _session_user(request)
    count = await db.replace_route_watches(watches, group_id=group_id, created_by=user)
    for host in await db.get_hosts_for_group(group_id):
        await route_monitor.recheck_watches(host)
    await _audit(
        "monitoring",
        "route_watches.updated",
        user=user,
        detail=f"group_id={group_id} count={count}",
        correlation_id=_corr_id(request),
    )
    rows = await db.list_route_watches(group_id=group_id)
    return {"group_id": group_id, "watches": [_watch_payload(r) for r in rows]}
