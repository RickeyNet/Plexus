"""
dashboards.py -- User-defined dashboards with configurable panels

Object scope: a dashboard is its owner's. The owner may share it
(``shared_with``, a ``{"roles", "groups"}`` rule of ``netcontrol.job_inputs``)
with user roles and access groups, who may then view it; only the owner and
admins change it, its panels or the sharing. A dashboard holds metric queries,
not data: each viewer's browser runs them through the scope-filtered metrics
API, so a shared dashboard shows a viewer only the hosts they may read. The
bandwidth and annotation data endpoints filter by the caller's hosts.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from netcontrol import job_inputs
from netcontrol.dashboard_checks import dashboard_checks
from netcontrol.object_scope import (
    HOST_NOT_FOUND,
    group_filter,
    readable_host_ids,
    request_scope,
    require_object_host,
    scope_exempt,
    scoped,
)
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _get_session,
    _session_user,
    caller_is_admin,
    require_owner_or_admin,
    time_param,
)
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.dashboards")


class DashboardCreate(BaseModel):
    name: str
    description: str = ""
    variables_json: str = "[]"
    layout_json: str = "{}"


class ShareRule(BaseModel):
    """Who besides the owner and admins may view a dashboard; empty: nobody."""

    roles: list[str] = Field(default_factory=list)
    groups: list[int] = Field(default_factory=list)


class DashboardUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    variables_json: str | None = None
    layout_json: str | None = None
    shared_with: ShareRule | None = None  # None leaves the sharing as it is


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


# ── Sharing ───────────────────────────────────────────────────────────────────


def _share_rule(dashboard: dict) -> dict:
    """The stored ``shared_with`` rule. One that no longer validates reads as
    empty (shared with nobody), so a damaged rule never opens a dashboard."""
    try:
        return job_inputs.normalize_rule(dashboard.get("shared_with"), "shared_with")
    except job_inputs.JobInputError:
        return {"roles": [], "groups": []}


def _shared_with_user(dashboard: dict, role: str, group_ids: list[int]) -> bool:
    """Whether the sharing rule names the user. Unlike a job permission, an
    empty rule lets nobody through."""
    rule = _share_rule(dashboard)
    return not job_inputs.is_open_rule(rule) and job_inputs.rule_allows(rule, role=role, group_ids=group_ids)


def _for_viewer(dashboard: dict, can_edit: bool) -> dict:
    """A dashboard as answered: ``can_edit``, and the sharing rule only for
    those who may change it."""
    out = {k: v for k, v in dashboard.items() if k != "shared_with"}
    out["can_edit"] = can_edit
    if can_edit:
        out["shared_with"] = _share_rule(dashboard)
    return out


async def _shareable_groups(request: Request, dashboard: dict) -> list[dict]:
    """The access groups the caller may share ``dashboard`` with: an admin every
    group, an owner the groups they are in, and either way those it is shared
    with now (so an owner can keep or drop one an admin added)."""
    groups = [{"id": int(g["id"]), "name": g["name"]} for g in await db.get_all_access_groups()]
    if await caller_is_admin(request):
        return groups
    _, own = await job_inputs.user_permissions(_get_session(request))
    allowed = {*own, *_share_rule(dashboard)["groups"]}
    return [g for g in groups if g["id"] in allowed]


async def _checked_share_rule(request: Request, dashboard: dict, payload: ShareRule) -> dict:
    """The sharing rule to store; 422 for an unknown role or a group the
    caller may not share with. A group that does not exist gets the same
    answer as one they may not name."""
    try:
        rule = job_inputs.normalize_rule(payload.model_dump(), "shared_with")
    except job_inputs.JobInputError as exc:
        raise HTTPException(status_code=422, detail={"message": exc.message, "fields": exc.fields}) from exc
    # A group already in the rule may stay, even one deleted since.
    allowed = {g["id"] for g in await _shareable_groups(request, dashboard)} | set(_share_rule(dashboard)["groups"])
    refused = sorted(set(rule["groups"]) - allowed)
    if refused:
        ids = ", ".join(map(str, refused))
        raise HTTPException(
            status_code=422,
            detail={
                "message": "You can share only with access groups you belong to.",
                "fields": {"shared_with.groups": f"Access group id(s) you cannot share with: {ids}"},
            },
        )
    return rule


def _share_text(rule: dict) -> str:
    """A sharing rule for the audit log."""
    if job_inputs.is_open_rule(rule):
        return "shared with nobody"
    roles = ", ".join(rule["roles"]) or "none"
    groups = ", ".join(map(str, rule["groups"])) or "none"
    return f"shared with: roles {roles}; access groups {groups}"


# ── Import and export ─────────────────────────────────────────────────────────

EXPORT_FORMAT = "plexus-dashboard"
EXPORT_VERSION = 1
CHART_TYPES = frozenset({"line", "bar", "gauge", "heatmap", "table", "toplist", "alertlist", "status", "text"})
MAX_IMPORT_PANELS = 100
MAX_IMPORT_BYTES = 1_000_000


# Mirrors TEXT_PANEL_MAX_LENGTH in the frontend (Dashboard/helpers.ts).
TEXT_PANEL_MAX_LENGTH = 2000


def _text_note_too_long(query: Any) -> bool:
    """Whether a panel query (a dict, or its JSON) holds a text note over the limit."""
    if isinstance(query, str):
        try:
            query = json.loads(query)
        except ValueError:
            return False
    note = query.get("text") if isinstance(query, dict) else None
    return isinstance(note, str) and len(note) > TEXT_PANEL_MAX_LENGTH


def _require_short_note(query: Any) -> None:
    if _text_note_too_long(query):
        raise HTTPException(status_code=422, detail=f"A text panel holds at most {TEXT_PANEL_MAX_LENGTH} characters.")


def _loads(text: str | None, kind: type, default: Any) -> Any:
    """``text`` as JSON of type ``kind``; ``default`` when empty or damaged,
    so an old row never stops an export."""
    try:
        value = json.loads(text or "")
    except ValueError:
        return default
    return value if isinstance(value, kind) else default


def _export_document(dashboard: dict) -> dict:
    """A dashboard as a file: its name, variables, layout and panels. No ids,
    owner or sharing, so an import is always the importer's own and private."""
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "name": dashboard["name"],
        "description": dashboard.get("description") or "",
        "variables": _loads(dashboard.get("variables_json"), list, []),
        "layout": _loads(dashboard.get("layout_json"), dict, {}),
        "panels": [
            {
                "title": p.get("title") or "",
                "chart_type": p.get("chart_type") or "line",
                "metric_query": _loads(p.get("metric_query_json"), dict, {}),
                "options": _loads(p.get("options_json"), dict, {}),
                "grid": {"x": p["grid_x"], "y": p["grid_y"], "w": p["grid_w"], "h": p["grid_h"]},
            }
            for p in dashboard.get("panels") or []
        ],
    }


def _invalid(fields: dict[str, str]) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"message": "This is not a dashboard file Plexus can import.", "fields": fields},
    )


def _text(value: Any, field: str, errors: dict[str, str], *, limit: int, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        errors[field] = "Must be text" + (" and not blank." if required else ".")
        return ""
    if len(value) > limit:
        errors[field] = f"Must be at most {limit} characters."
        return ""
    return value.strip() if required else value


def _grid_value(grid: dict, key: str, field: str, errors: dict[str, str], *, low: int, high: int) -> int:
    value = grid.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        errors[field] = f"Must be a whole number from {low} to {high}."
        return low
    return value


def _query_ref(query: dict, key: str) -> int | None:
    """The inventory id a panel query holds under ``host`` or ``group``; a
    name, ``*`` or blank names none."""
    value = query.get(key)
    text = str(value).strip() if value is not None else ""
    # Only plain 0-9 digits are an id: str.isdigit() also accepts characters
    # such as a superscript two, which int() rejects. A run too long for a
    # database id (int() also refuses thousands of digits) is capped at a value
    # no inventory row holds, so the import names it as unavailable.
    if not (text.isascii() and text.isdigit()):
        return None
    return min(int(text), _NO_SUCH_ID) if len(text) <= 18 else _NO_SUCH_ID


_NO_SUCH_ID = 2**31 - 1  # the largest id the inventory tables hold


async def _checked_import(request: Request, document: Any) -> dict:
    """The dashboard row and panel rows an import file holds, or a 422 naming
    every field that fails: its shape, and each host or group it points at
    that does not exist here or that the caller may not read (one answer for
    both, so an import names no one else's inventory)."""
    errors: dict[str, str] = {}
    if not isinstance(document, dict) or document.get("format") != EXPORT_FORMAT:
        raise _invalid({"format": f'Must be "{EXPORT_FORMAT}".'})
    if document.get("version") != EXPORT_VERSION:
        raise _invalid({"version": f"This Plexus reads version {EXPORT_VERSION} files."})
    if len(json.dumps(document)) > MAX_IMPORT_BYTES:
        raise _invalid({"file": f"Must be smaller than {MAX_IMPORT_BYTES // 1000} KB."})
    name = _text(document.get("name"), "name", errors, limit=200, required=True)
    description = _text(document.get("description"), "description", errors, limit=2000)
    variables = document.get("variables", [])
    if not isinstance(variables, list) or not all(isinstance(v, dict) for v in variables):
        errors["variables"] = "Must be a list of objects."
        variables = []
    layout = document.get("layout", {})
    if not isinstance(layout, dict):
        errors["layout"] = "Must be an object."
        layout = {}
    raw_panels = document.get("panels", [])
    if not isinstance(raw_panels, list) or len(raw_panels) > MAX_IMPORT_PANELS:
        errors["panels"] = f"Must be a list of at most {MAX_IMPORT_PANELS} panels."
        raw_panels = []
    panels: list[dict] = []
    refs: list[tuple[str, str, int]] = []  # (field path, "host" | "group", inventory id)
    for n, variable in enumerate(variables):
        kind = variable.get("type")
        ref = _query_ref(variable, "default") if kind in ("host", "group") else None
        if ref is not None:
            refs.append((f"variables[{n}].default", kind, ref))
    for i, raw in enumerate(raw_panels):
        at = f"panels[{i}]"
        if not isinstance(raw, dict):
            errors[at] = "Must be an object."
            continue
        title = _text(raw.get("title"), f"{at}.title", errors, limit=200)
        chart_type = raw.get("chart_type")
        if chart_type not in CHART_TYPES:
            errors[f"{at}.chart_type"] = "Must be one of: " + ", ".join(sorted(CHART_TYPES)) + "."
            chart_type = "line"
        query, options, grid = raw.get("metric_query", {}), raw.get("options", {}), raw.get("grid", {})
        shapes_ok = True
        for key, value in (("metric_query", query), ("options", options), ("grid", grid)):
            if not isinstance(value, dict):
                errors[f"{at}.{key}"] = "Must be an object."
                shapes_ok = False
        if not shapes_ok:
            continue
        if _text_note_too_long(query):
            errors[f"{at}.metric_query.text"] = f"Must be at most {TEXT_PANEL_MAX_LENGTH} characters."
            continue
        for kind in ("host", "group"):
            ref = _query_ref(query, kind)
            if ref is not None:
                refs.append((f"panels[{i}].metric_query.{kind}", kind, ref))
        panels.append(
            {
                "title": title,
                "chart_type": chart_type,
                "metric_query_json": json.dumps(query),
                "options_json": json.dumps(options),
                "grid_x": _grid_value(grid, "x", f"{at}.grid.x", errors, low=0, high=1000),
                "grid_y": _grid_value(grid, "y", f"{at}.grid.y", errors, low=0, high=100000),
                "grid_w": _grid_value(grid, "w", f"{at}.grid.w", errors, low=1, high=1000),
                "grid_h": _grid_value(grid, "h", f"{at}.grid.h", errors, low=1, high=1000),
            }
        )
    if refs:
        scope = await request_scope(request)
        found = {int(h["id"]) for h in await db.get_hosts_by_ids(sorted({r for _, k, r in refs if k == "host"}))}
        readable = await readable_host_ids(scope)  # None: unrestricted
        groups = {r: await db.get_group(r) for r in {r for _, k, r in refs if k == "group"}}
        for field, kind, ref in refs:
            if kind == "host":
                ok = ref in found and (readable is None or ref in readable)
            else:
                ok = groups[ref] is not None and scope.can_read_group(ref)
            if not ok:
                errors[field] = f"The {kind} {ref} is not available here."
    if errors:
        raise _invalid(errors)
    return {
        "name": name,
        "description": description,
        "layout_json": json.dumps(layout),
        "variables_json": json.dumps(variables),
        "panels": panels,
    }


@router.get("/api/dashboards/{dashboard_id}/export")
@scope_exempt("a dashboard its owner shares by role; holds no host data")
async def export_dashboard_api(dashboard_id: int, request: Request) -> dict:
    """The dashboard as an importable file (anyone who may open it)."""
    dashboard = await get_dashboard_api(dashboard_id, request)
    return _export_document(dashboard)


@router.post("/api/dashboards/import", status_code=201)
@scope_exempt("user-owned dashboard, owner-scoped; hosts and groups it names are checked against the caller's scope")
async def import_dashboard_api(request: Request, document: dict[str, Any]):
    """Create a private dashboard of the caller's from an exported file. All
    or nothing: the file is checked whole first, then stored in one step."""
    checked = await _checked_import(request, document)
    dashboard = await db.import_dashboard(owner=_session_user(request), **checked)
    await _audit(
        "dashboards",
        "dashboard.import",
        user=_session_user(request) or "api-token",
        detail=f"dashboard {dashboard['id']} '{dashboard['name']}' imported with {len(checked['panels'])} panels",
        correlation_id=_corr_id(request),
    )
    LOGGER.info("Dashboard imported: %s (id=%s)", dashboard["name"], dashboard["id"])
    return _for_viewer(dashboard, True)


# ── Dashboard CRUD ────────────────────────────────────────────────────────────


@router.get("/api/dashboards")
@scope_exempt("a dashboard its owner shares by role; holds no host data")
async def list_dashboards_api(request: Request):
    # Non-admin users see their own dashboards and those shared with them;
    # admins and API-token callers see all.
    if await caller_is_admin(request):
        return {"dashboards": [_for_viewer(d, True) for d in await db.list_dashboards()]}
    user = _session_user(request)
    role, group_ids = await job_inputs.user_permissions(_get_session(request))
    return {
        "dashboards": [
            _for_viewer(d, d["owner"] == user)
            for d in await db.list_dashboards(owner=user)
            if d["owner"] == user or _shared_with_user(d, role, group_ids)
        ]
    }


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
    return _for_viewer(dashboard, True)


@router.get("/api/dashboards/{dashboard_id}")
@scope_exempt("a dashboard its owner shares by role; holds no host data")
async def get_dashboard_api(dashboard_id: int, request: Request):
    dashboard = await db.get_dashboard(dashboard_id)
    if not dashboard:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    try:
        await require_owner_or_admin(request, dashboard.get("owner"))
    except HTTPException:
        role, group_ids = await job_inputs.user_permissions(_get_session(request))
        if not _shared_with_user(dashboard, role, group_ids):
            raise
        return _for_viewer(dashboard, False)
    return _for_viewer(dashboard, True)


@router.get("/api/dashboards/{dashboard_id}/share-options")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def dashboard_share_options_api(dashboard_id: int, request: Request) -> dict:
    """The access groups the caller may share this dashboard with (id and name)."""
    existing = await db.get_dashboard(dashboard_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, existing.get("owner"))
    return {"groups": await _shareable_groups(request, existing)}


@router.put("/api/dashboards/{dashboard_id}")
@scope_exempt("user-owned dashboard, owner-scoped; holds no host data")
async def update_dashboard_api(dashboard_id: int, payload: DashboardUpdate, request: Request):
    existing = await db.get_dashboard(dashboard_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    await require_owner_or_admin(request, existing.get("owner"))
    rule = None
    if payload.shared_with is not None:
        rule = await _checked_share_rule(request, existing, payload.shared_with)
    updated = await db.update_dashboard(
        dashboard_id,
        name=payload.name,
        description=payload.description,
        variables_json=payload.variables_json,
        layout_json=payload.layout_json,
        shared_with=None if rule is None else "" if job_inputs.is_open_rule(rule) else json.dumps(rule),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    if rule is not None and rule != _share_rule(existing):
        await _audit(
            "dashboards",
            "dashboard.share",
            user=_session_user(request) or "api-token",
            detail=f"dashboard {dashboard_id} '{existing['name']}' {_share_text(rule)}",
            correlation_id=_corr_id(request),
        )
    return _for_viewer(updated, True)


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
    _require_short_note(payload.metric_query_json)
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
    _require_short_note(payload.metric_query_json)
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
