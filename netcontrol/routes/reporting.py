"""
reporting.py -- Report generation and CSV export for availability,
compliance, and interface utilization data.

Object scope (``router``): a report definition or run reaches the scope
through the ``group_id``/``host_id`` of its parameters (models
``report_definition`` and ``report_run``; one with neither covers the whole
estate and is for unrestricted callers only). A scoped caller generates and
exports only reports for an inventory group or host they may read (the
network documentation topology then shows only their hosts as inventory
nodes); IPAM reports are refused for them (403).
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import math
import os
import re
from datetime import UTC, datetime, timedelta
from xml.sax.saxutils import escape as _xml_escape

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from netcontrol import custom_oids
from netcontrol.csv_cells import csv_text_row
from netcontrol.db_errors import client_error_for
from netcontrol.object_scope import (
    SCOPED_REFUSED_DETAIL,
    ScopeModel,
    filter_rows,
    readable_host_ids,
    refuse_scoped,
    register_model,
    request_scope,
    require_group,
    require_host,
    require_new_row,
    require_row,
    scope_exempt,
    scoped,
)
from netcontrol.routes.shared import _audit, _corr_id, _get_session, _session_user, require_owner_or_admin
from netcontrol.sample_history import history_complete
from netcontrol.telemetry import configure_logging, increment_metric, redact_value

router = APIRouter()
# Custom OID profiles configure what the SNMP poller collects, so they are
# gated on `monitoring` (app.py) rather than `reports`; the UI shows them on
# the Monitoring page. They are fleet-wide (no host data): every caller with
# `monitoring` reads them. The poller sends their OIDs to every matching
# device with the stored SNMP credentials and stores the answers, so
# creating, changing and deleting one is admin-only, as the vendor OID
# overrides are (oid_profiles_admin_router).
oid_profiles_router = APIRouter()
oid_profiles_admin_router = APIRouter()
LOGGER = configure_logging("plexus.reporting")

REPORT_SCHEDULER_ENABLED = os.getenv("APP_REPORT_SCHEDULER_ENABLED", "true").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
REPORT_SCHEDULER_POLL_SECONDS = max(30, int(os.getenv("APP_REPORT_SCHEDULER_POLL_SECONDS", "60")))
REPORT_SCHEDULER_MAX_RUNS_PER_CYCLE = max(1, min(50, int(os.getenv("APP_REPORT_SCHEDULER_MAX_RUNS_PER_CYCLE", "10"))))
REPORT_RUN_RETENTION_DAYS = max(7, int(os.getenv("APP_REPORT_RUN_RETENTION_DAYS", "120")))


# Report definitions and runs reach the object scope through the group and
# host of their parameters (``scope_group_id``/``scope_host_id``, set by
# ``_scope_keys``); one with neither covers the whole estate.
register_model(
    ScopeModel(
        "report_definition",
        {"group": "scope_group_id", "host": "scope_host_id"},
        not_found="Report not found",
        description="Report definitions (by the inventory group or host they report on)",
    )
)
register_model(
    ScopeModel(
        "report_run",
        {"group": "scope_group_id", "host": "scope_host_id"},
        not_found="Report run not found",
        description="Report runs (by the inventory group or host they report on)",
    )
)
_IPAM_REPORT_TYPES = frozenset({"ipam_utilization", "ipam_forecast", "ipam_history"})
_SCOPED_REPORT_DETAIL = "Pick an inventory group or host in your scope for this report"
# The longest window a report export takes: ten years, far inside what the
# date arithmetic of the queries holds.
MAX_REPORT_DAYS = 3650
# The day window a saved or generated report takes from its parameters, by
# report type: the parameter's name and its default.
_REPORT_DAY_PARAMS = {
    "availability": ("days", 30),
    "interface": ("days", 30),
    "sla": ("days", 30),
    "alert": ("days", 30),
    "capacity": ("days", 90),
    "ipam_forecast": ("lookback_days", 30),
    "ipam_history": ("days", 90),
}


def _int_or_none(value) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except TypeError, ValueError:
        return None


def _scope_keys(row: dict | None) -> dict | None:
    """``row`` (a report definition or run) with ``scope_group_id`` and
    ``scope_host_id`` from its parameters."""
    return None if row is None else _with_scope_keys(row)


def _with_scope_keys(row: dict) -> dict:
    params = _parse_report_params(row.get("parameters_json"))
    row["scope_group_id"] = _int_or_none(params.get("group_id"))
    row["scope_host_id"] = _int_or_none(params.get("host_id"))
    return row


def _strip_scope_keys(row: dict) -> dict:
    row.pop("scope_group_id", None)
    row.pop("scope_host_id", None)
    return row


async def _report_scope(request: Request, report_type: str, params: dict) -> frozenset[int] | None:
    """For a scoped caller: 403 for an IPAM report or one with neither a
    group nor a host, 404 when its group or host is outside their read
    scope; else their readable host ids. ``None`` (no filter) for an
    unrestricted caller."""
    if (await request_scope(request)).unrestricted:
        return None
    if str(report_type or "").strip().lower() in _IPAM_REPORT_TYPES:
        raise HTTPException(status_code=403, detail=SCOPED_REFUSED_DETAIL)
    group_id, host_id = params.get("group_id"), params.get("host_id")
    if group_id in (None, "") and host_id in (None, ""):
        raise HTTPException(status_code=403, detail=_SCOPED_REPORT_DETAIL)
    if group_id not in (None, ""):
        gid = _int_or_none(group_id)
        if gid is None:
            raise HTTPException(status_code=404, detail="Group not found")
        await require_group(request, gid)
    if host_id not in (None, ""):
        hid = _int_or_none(host_id)
        if hid is None:
            raise HTTPException(status_code=404, detail="Host not found")
        await require_host(request, hid)
    return await readable_host_ids(request)


def _report_channel_id(params: dict) -> str:
    """The notification channel a scheduled report is delivered through
    (``channel_id`` in its parameters), or ''."""
    value = params.get("channel_id")
    return value.strip() if isinstance(value, str) else ""


def _check_report_channel(params: dict) -> None:
    """422 when the parameters name a channel that is not a string or not a
    configured notification channel."""
    value = params.get("channel_id")
    if value in (None, ""):
        return
    from netcontrol.routes import state

    if not isinstance(value, str) or value.strip() not in {c.id for c in state.NOTIFICATION_CHANNELS}:
        raise HTTPException(status_code=422, detail="channel_id must be a configured notification channel")


async def _report_run(request: Request, run_id: int) -> dict:
    """The report run; 404 when unknown or outside the caller's read scope."""
    run = await require_row(request, "report_run", _scope_keys(await db.get_report_run(run_id)))
    return _strip_scope_keys(run)


class ReportDefinitionCreate(BaseModel):
    name: str
    report_type: str = "availability"
    parameters_json: str = "{}"
    schedule: str = ""


# ── Report Definitions CRUD ──────────────────────────────────────────────────


@router.get("/api/reports")
@scoped("list")
async def list_reports(request: Request):
    reports = await db.list_report_definitions()
    if (await request_scope(request)).unrestricted:
        return {"reports": reports}
    visible = await filter_rows("report_definition", [_with_scope_keys(r) for r in reports], request)
    return {"reports": [_strip_scope_keys(r) for r in visible]}


@router.post("/api/reports", status_code=201)
@scoped("create")
async def create_report(payload: ReportDefinitionCreate, request: Request):
    params = _parse_report_params(payload.parameters_json)
    # Refused at save, so a definition its scheduled runs would fail on is
    # never stored.
    report_type = payload.report_type.strip().lower()
    if report_type in _REPORT_DAY_PARAMS:
        _report_days(report_type, params)
    _check_report_channel(params)
    if (await request_scope(request)).restricted:
        await _report_scope(request, payload.report_type, params)
        await require_new_row(request, "report_definition", _scope_keys({"parameters_json": params}) or {})
    owner = _session_user(request)
    report = await db.create_report_definition(
        name=payload.name,
        report_type=payload.report_type,
        parameters_json=payload.parameters_json,
        schedule=payload.schedule,
        created_by=owner,
    )
    LOGGER.info("Report created: %s (id=%s)", payload.name, report.get("id"))
    return report


class ReportDefinitionUpdate(BaseModel):
    name: str
    parameters_json: str = "{}"
    schedule: str = ""


@router.put("/api/reports/{report_id}")
@scoped("report_definition")
async def update_report(report_id: int, payload: ReportDefinitionUpdate, request: Request):
    """Change a saved definition's name, parameters and schedule (an empty
    schedule or ``off`` disables it). Its report type and owner stay."""
    definition = await db.get_report_definition(report_id)
    if definition is None:
        raise HTTPException(status_code=404, detail="Report not found")
    if (await request_scope(request)).restricted:
        await require_row(request, "report_definition", _scope_keys(dict(definition)), write=True)
    await require_owner_or_admin(request, definition.get("created_by"))
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name is required")
    params = _parse_report_params(payload.parameters_json)
    report_type = str(definition.get("report_type") or "").strip().lower()
    if report_type in _REPORT_DAY_PARAMS:
        _report_days(report_type, params)
    _check_report_channel(params)
    if (await request_scope(request)).restricted:
        await _report_scope(request, report_type, params)
        await require_new_row(request, "report_definition", _scope_keys({"parameters_json": params}) or {})
    updated = await db.update_report_definition(report_id, name, payload.parameters_json, payload.schedule.strip())
    if updated is None:
        raise HTTPException(status_code=404, detail="Report not found")
    LOGGER.info("Report updated: %s (id=%s)", name, report_id)
    return updated


@router.delete("/api/reports/{report_id}")
@scoped("report_definition")
async def delete_report(report_id: int, request: Request):
    definition = await db.get_report_definition(report_id)
    if (await request_scope(request)).restricted:
        await require_row(request, "report_definition", _scope_keys(definition), write=True)
    if definition is not None:
        # Every holder of the feature sees the saved definitions; only the
        # user who saved one, or an admin, deletes it.
        await require_owner_or_admin(request, definition.get("created_by"))
    deleted = await db.delete_report_definition(report_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Report not found")
    return {"status": "deleted"}


@router.get("/api/reports/runs")
@scoped("list")
async def list_report_runs(
    request: Request,
    report_id: int | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=1000),
):
    if (await request_scope(request)).unrestricted:
        return {"runs": await db.get_report_runs(report_id, limit)}
    return {"runs": await db.get_report_runs(report_id, limit, run_ids=await _visible_report_run_ids(request))}


async def _visible_report_run_ids(request: Request) -> set[int]:
    """The ids of the report runs a scoped caller may read (by the group
    and host of each run's parameters; a light read of every run)."""
    conn = await db.get_db(read_only=True)
    try:
        cursor = await conn.execute("SELECT id, parameters_json FROM report_runs")
        rows = [{"id": r[0], "parameters_json": r[1]} for r in await cursor.fetchall()]
    finally:
        await conn.close()
    visible = await filter_rows("report_run", [_with_scope_keys(r) for r in rows], request)
    return {int(r["id"]) for r in visible}


# ── Report Generation ────────────────────────────────────────────────────────


_SCHEDULE_TOKEN_RE = re.compile(r"^\s*(?:every\s+)?(\d+)\s*([smhdw])\s*$")


def _parse_schedule_interval_seconds(schedule: str) -> int | None:
    """Parse report schedule text into an interval in seconds."""
    raw = str(schedule or "").strip().lower()
    if not raw or raw in {"off", "none", "disabled", "manual"}:
        return None

    named = {
        "@hourly": 3600,
        "hourly": 3600,
        "@daily": 86400,
        "daily": 86400,
        "@weekly": 7 * 86400,
        "weekly": 7 * 86400,
        "@monthly": 30 * 86400,
        "monthly": 30 * 86400,
    }
    if raw in named:
        return named[raw]

    match = _SCHEDULE_TOKEN_RE.match(raw)
    if not match:
        return None

    amount = max(1, int(match.group(1)))
    unit = match.group(2)
    multiplier = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[unit]
    return amount * multiplier


def _parse_report_params(parameters_json: str | dict | None) -> dict:
    if isinstance(parameters_json, dict):
        return parameters_json
    if not parameters_json:
        return {}
    try:
        parsed = json.loads(parameters_json)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _parse_db_datetime_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        candidate = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(candidate)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except Exception:
        return None


def _is_report_definition_due(report_def: dict, now_utc: datetime) -> bool:
    interval = _parse_schedule_interval_seconds(str(report_def.get("schedule") or ""))
    if not interval:
        return False
    last_run = _parse_db_datetime_utc(report_def.get("last_run_at"))
    if last_run is None:
        return True
    elapsed = (now_utc - last_run).total_seconds()
    return elapsed >= interval


def _report_days(report_type: str, params: dict) -> int:
    """The day window in the parameters of a report of ``report_type`` (one
    of ``_REPORT_DAY_PARAMS``), held to the range the exports take (422
    outside it)."""
    key, default = _REPORT_DAY_PARAMS[report_type]
    value = params.get(key)
    days = default if value is None else _int_or_none(value)
    if days is None or not 1 <= days <= MAX_REPORT_DAYS:
        raise HTTPException(status_code=422, detail=f"{key} must be a whole number from 1 to {MAX_REPORT_DAYS}")
    return days


# Most interfaces a capacity report lists (the ones nearest their threshold).
CAPACITY_REPORT_MAX_ROWS = 500


def _capacity_threshold(params: dict) -> float:
    """The utilization % a capacity report estimates a time-to-reach for
    (default 80); 422 outside 0 to 1000."""
    raw = params.get("threshold_pct")
    try:
        value = 80.0 if raw in (None, "") else float(raw)
    except TypeError, ValueError:
        value = math.nan
    if not 0 < value <= 1000:
        raise HTTPException(status_code=422, detail="threshold_pct must be a number above 0 and up to 1000")
    return value


async def _capacity_report_rows(params: dict, visible_hosts: frozenset[int] | None) -> list[dict]:
    """Capacity report: one row per interface with two days or more of daily
    utilization history in the last ``days``, a straight line through its
    daily 95th percentile and when that line reaches ``threshold_pct``, the
    interfaces nearest it first (the estimate of ``/api/metrics/interface-capacity``).
    A scoped caller's report holds only the hosts they may read."""
    from netcontrol.routes.metrics_engine import interface_capacity_estimate

    days = _report_days("capacity", params)
    threshold = _capacity_threshold(params)
    group_id = _int_or_none(params.get("group_id"))
    host_id = _int_or_none(params.get("host_id"))
    host_ids: set[int] | None = None if visible_hosts is None else set(visible_hosts)
    if host_id is not None:
        host_ids = {host_id} if host_ids is None else host_ids & {host_id}
    if group_id is not None:
        in_group = {int(h["id"]) for h in await db.get_hosts_for_group(group_id)}
        host_ids = in_group if host_ids is None else host_ids & in_group
    if host_ids is not None and not host_ids:
        return []
    now = datetime.now(UTC)
    trends = await db.interface_utilization_trends(
        (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S+00"),
        host_ids=None if host_ids is None else sorted(host_ids),
    )
    rows = []
    for t in trends:
        est = interface_capacity_estimate(t, threshold, now)
        slope = t.get("slope")
        current = (
            None if slope is None or t.get("intercept") is None else slope * now.timestamp() / 86400 + t["intercept"]
        )
        if est is not None:
            status = "at threshold" if est["reached"] else "heading for threshold"
        else:
            status = "not heading for threshold"
        rows.append(
            {
                "host_id": t["host_id"],
                "hostname": t.get("hostname") or f"host-{t['host_id']}",
                "if_index": t["if_index"],
                "if_name": t.get("if_name") or f"ifIndex {t['if_index']}",
                "if_speed_mbps": t.get("if_speed_mbps") or "",
                "days_of_history": t["days"],
                "latest_day": t.get("latest_day") or "",
                "latest_utilization_pct": "" if t.get("latest") is None else round(t["latest"], 2),
                "peak_utilization_pct": "" if t.get("peak") is None else round(t["peak"], 2),
                "trend_utilization_pct": "" if current is None else round(current, 2),
                "slope_pct_per_day": "" if slope is None else round(slope, 4),
                "threshold_pct": threshold,
                "status": status,
                "days_until_threshold": "" if est is None or est["days_until"] is None else est["days_until"],
                "threshold_date": "" if est is None or est["date"] is None else est["date"],
            }
        )
    order = {"at threshold": 0, "heading for threshold": 1, "not heading for threshold": 2}
    rows.sort(
        key=lambda r: (
            order[r["status"]],
            r["days_until_threshold"] if r["days_until_threshold"] != "" else float("inf"),
            r["hostname"],
            r["if_name"],
        )
    )
    return rows[:CAPACITY_REPORT_MAX_ROWS]


async def _generate_report_rows(
    report_type: str, params: dict, visible_hosts: frozenset[int] | None = None
) -> list[dict]:
    group_id = params.get("group_id")
    host_id = params.get("host_id")

    if report_type == "availability":
        return await db.generate_availability_report_data(group_id, _report_days(report_type, params))
    if report_type == "sla":
        rows = await db.generate_sla_report_data(
            _int_or_none(group_id), _int_or_none(host_id), _report_days(report_type, params)
        )
        # A scoped caller's report holds only the hosts they may read.
        return rows if visible_hosts is None else [r for r in rows if int(r["host_id"]) in visible_hosts]
    if report_type == "alert":
        rows = await db.generate_alert_report_data(
            _int_or_none(group_id), _int_or_none(host_id), _report_days(report_type, params)
        )
        # A scoped caller's report holds only the hosts they may read; alerts of no host are left out.
        return rows if visible_hosts is None else [r for r in rows if r["host_id"] in visible_hosts]
    if report_type == "capacity":
        return await _capacity_report_rows(params, visible_hosts)
    if report_type == "compliance":
        return await db.generate_compliance_report_data(group_id)
    if report_type == "interface":
        return await db.generate_interface_report_data(host_id, group_id, _report_days(report_type, params))
    if report_type == "network_documentation":
        return await db.generate_network_documentation_report_data(group_id)
    if report_type == "ipam_utilization":
        return await db.generate_ipam_utilization_report_data(
            vrf_name=params.get("vrf_name"),
            threshold_pct=float(params.get("threshold_pct", 0.0)),
        )
    if report_type == "ipam_forecast":
        return await db.generate_ipam_forecast_report_data(
            vrf_name=params.get("vrf_name"),
            lookback_days=_report_days(report_type, params),
            target_pct=float(params.get("target_pct", 90.0)),
            min_points=int(params.get("min_points", 2)),
        )
    if report_type == "ipam_history":
        return await db.generate_ipam_history_report_data(
            address=params.get("address"),
            hostname=params.get("hostname"),
            vrf_name=params.get("vrf_name"),
            days=_report_days(report_type, params),
            limit=int(params.get("limit", 1000)),
        )
    raise HTTPException(status_code=400, detail=f"Unknown report type: {report_type}")


def _scheduled_filename_prefix(report_type: str) -> str:
    safe = re.sub(r"[^a-z0-9_]+", "_", str(report_type or "report").strip().lower())
    safe = safe.strip("_") or "report"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{safe}_{stamp}"


async def _persist_report_artifacts(
    run_id: int,
    report_id: int | None,
    report_type: str,
    rows: list[dict],
    params: dict,
    visible_hosts: frozenset[int] | None = None,
) -> list[dict]:
    """Persist generated artifacts for a report run (``visible_hosts``:
    the hosts a scoped caller may read, for the topology)."""
    artifacts: list[dict] = []
    prefix = _scheduled_filename_prefix(report_type)

    # Rendering is pure CPU on plain rows: off the event loop.
    csv_data = await asyncio.to_thread(_rows_to_csv, rows)
    artifacts.append(
        await db.create_report_artifact(
            run_id=run_id,
            report_id=report_id,
            artifact_type="csv",
            file_name=f"{prefix}.csv",
            media_type="text/csv",
            content_text=csv_data,
        )
    )

    if report_type in {"ipam_utilization", "ipam_forecast"}:
        title = (
            "Plexus IPAM Subnet Utilization" if report_type == "ipam_utilization" else "Plexus IPAM Exhaustion Forecast"
        )
        pdf_bytes = await asyncio.to_thread(_render_tabular_pdf, title, rows)
        artifacts.append(
            await db.create_report_artifact(
                run_id=run_id,
                report_id=report_id,
                artifact_type="pdf",
                file_name=f"{prefix}.pdf",
                media_type="application/pdf",
                content_blob=pdf_bytes,
            )
        )

    if report_type == "network_documentation":
        group_id = params.get("group_id")
        graph = await _build_network_doc_topology(group_id, visible_hosts=visible_hosts)
        svg = await asyncio.to_thread(_render_network_doc_svg, graph, group_id)
        drawio_xml = await asyncio.to_thread(_render_network_doc_drawio, graph, group_id)
        pdf_bytes = await asyncio.to_thread(_render_network_doc_pdf, rows, group_id=group_id)
        artifacts.append(
            await db.create_report_artifact(
                run_id=run_id,
                report_id=report_id,
                artifact_type="svg",
                file_name=f"{prefix}.svg",
                media_type="image/svg+xml",
                content_text=svg,
            )
        )
        artifacts.append(
            await db.create_report_artifact(
                run_id=run_id,
                report_id=report_id,
                artifact_type="drawio",
                file_name=f"{prefix}.drawio",
                media_type="application/vnd.jgraph.mxfile",
                content_text=drawio_xml,
            )
        )
        artifacts.append(
            await db.create_report_artifact(
                run_id=run_id,
                report_id=report_id,
                artifact_type="pdf",
                file_name=f"{prefix}.pdf",
                media_type="application/pdf",
                content_blob=pdf_bytes,
            )
        )

    return artifacts


async def _execute_report_run(
    *,
    report_id: int | None,
    report_type: str,
    params: dict,
    persist_artifacts: bool = False,
    include_rows: bool = True,
    visible_hosts: frozenset[int] | None = None,
) -> dict:
    """Execute one report run, persist run status/results, and optionally artifacts."""
    run = await db.create_report_run(
        report_id=report_id,
        report_type=report_type,
        parameters_json=json.dumps(params),
    )

    artifacts: list[dict] = []
    try:
        rows = await _generate_report_rows(report_type, params, visible_hosts)

        await db.complete_report_run(run["id"], json.dumps(rows, default=str), len(rows), "completed")

        if persist_artifacts:
            artifacts = await _persist_report_artifacts(
                run_id=run["id"],
                report_id=report_id,
                report_type=report_type,
                rows=rows,
                params=params,
                visible_hosts=visible_hosts,
            )

        response = {
            "run_id": run["id"],
            "report_type": report_type,
            "row_count": len(rows),
            "artifact_count": len(artifacts),
            "artifacts": artifacts,
        }
        if include_rows:
            response["rows"] = rows
        return response
    except HTTPException:
        await db.complete_report_run(run["id"], "{}", 0, "error")
        raise
    except Exception as exc:
        # A value the database refused is the caller's mistake: the run is
        # closed as failed and the error answered as one, not logged as a
        # failure of the server.
        refused = client_error_for(exc) is not None
        if not refused:
            LOGGER.error("Report generation failed (type=%s): %s", report_type, exc)
        await db.complete_report_run(run["id"], json.dumps({"error": "generation_failed"}), 0, "error")
        if refused:
            raise
        raise HTTPException(status_code=500, detail="Report generation failed - see server logs")


# The most file bytes one report email carries; larger runs are sent without
# the files and say so (mail servers commonly refuse about 10 MB or more).
_REPORT_MAIL_MAX_BYTES = 8 * 1024 * 1024


async def _report_mail_files(outcome: dict) -> tuple[list[tuple[str, str, bytes]], str]:
    """The files a run kept, as (name, media type, bytes) for an email, and
    a note when they were left off for size."""
    files: list[tuple[str, str, bytes]] = []
    for kept in outcome.get("artifacts") or []:
        full = await db.get_report_artifact(int(kept["id"])) if kept.get("id") else None
        if not full:
            continue
        blob = full.get("content_blob")
        if isinstance(blob, memoryview):
            blob = blob.tobytes()
        data = (
            bytes(blob)
            if isinstance(blob, (bytes, bytearray)) and len(blob) > 0
            else str(full.get("content_text") or "").encode("utf-8")
        )
        name = os.path.basename(str(full.get("file_name") or f"artifact_{kept['id']}.txt"))
        files.append((name, str(full.get("media_type") or "application/octet-stream"), data))
    if sum(len(f[2]) for f in files) > _REPORT_MAIL_MAX_BYTES:
        return [], "The files are too large to attach."
    return files, ""


def _report_notice(report_def: dict, report_type: str, outcome: dict, attached: bool = False, note: str = "") -> dict:
    """The notice a scheduled report's run is delivered as: shaped like an
    alert, so every channel type sends it (``notification_channels.deliver``)."""
    name = str(report_def.get("name") or report_type)
    files = ", ".join(str(a.get("file_name") or "") for a in outcome.get("artifacts") or [] if a.get("file_name"))
    lines = [
        f"Report: {name} ({report_type})",
        f"Rows: {outcome.get('row_count', 0)}",
        f"Run: #{outcome.get('run_id')}",
    ]
    if files:
        lines.append(f"Files: {files}")
    if note:
        lines.append(note)
    lines.append("The files are attached." if attached else "Open Reports > History in Plexus to download them.")
    return {
        "event": "report",
        "alert_id": None,
        "host_id": None,
        "hostname": "Plexus reports",
        "severity": "info",
        "metric": "report",
        "alert_type": "report",
        "notice_title": f"[Plexus] Report ready: {name}",
        "message": "\n".join(lines),
        "dedup_key": f"plexus:report:{report_def.get('id')}",
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


async def _deliver_report_run(report_def: dict, report_type: str, params: dict, outcome: dict) -> bool:
    """Send a finished scheduled run through the channel its report names
    and keep the result on the run (``delivery_status`` ``sent`` or
    ``failed``). True when it was sent or the report names no channel; a
    failed delivery never fails the run."""
    channel_id = _report_channel_id(params)
    if not channel_id:
        return True
    from netcontrol.routes import notification_channels, state

    cfg = next((c for c in state.NOTIFICATION_CHANNELS if c.id == channel_id), None)
    run_id = int(outcome["run_id"])
    if cfg is None or not cfg.enabled:
        label = cfg.name if cfg else channel_id
        error = "The notification channel is disabled" if cfg else "The notification channel no longer exists"
        await db.set_report_run_delivery(run_id, "failed", label, error)
        return False
    try:
        files: list[tuple[str, str, bytes]] = []
        note = ""
        if cfg.type == "email":
            files, note = await _report_mail_files(outcome)
        notice = _report_notice(report_def, report_type, outcome, attached=bool(files), note=note)
        if files:
            await notification_channels.deliver(cfg, notice, files)
        else:
            await notification_channels.deliver(cfg, notice)
    except Exception as exc:
        # The text drops the channel's stored secrets (``_error_text``).
        error = notification_channels._error_text(cfg, exc)
        LOGGER.warning("report scheduler: report_id=%s delivery via %s failed: %s", report_def.get("id"), cfg.id, error)
        await db.set_report_run_delivery(run_id, "failed", cfg.name, error)
        return False
    await db.set_report_run_delivery(run_id, "sent", cfg.name)
    return True


async def _run_scheduled_reports_once() -> dict:
    """Execute due scheduled report definitions exactly once."""
    if not REPORT_SCHEDULER_ENABLED:
        return {"enabled": False, "definitions_checked": 0, "due": 0, "ran": 0, "errors": 0}

    definitions = await db.list_report_definitions()
    now_utc = datetime.now(UTC)
    due_defs = [d for d in definitions if _is_report_definition_due(d, now_utc)]
    due_defs = due_defs[:REPORT_SCHEDULER_MAX_RUNS_PER_CYCLE]

    ran = 0
    errors = 0
    delivery_failed = 0
    for report_def in due_defs:
        report_id = int(report_def.get("id") or 0)
        report_type = str(report_def.get("report_type") or "availability").strip().lower()
        params = _parse_report_params(report_def.get("parameters_json"))
        # A stored interface report waits (stays due) while the interface
        # history from before migration 0144 is still moving in.
        if report_type == "interface" and not await history_complete("interface_ts"):
            continue

        try:
            outcome = await _execute_report_run(
                report_id=report_id,
                report_type=report_type,
                params=params,
                persist_artifacts=True,
                include_rows=False,
            )
            await db.update_report_definition_last_run(report_id)
            ran += 1
            if not await _deliver_report_run(report_def, report_type, params, outcome):
                delivery_failed += 1
        except HTTPException as exc:
            errors += 1
            LOGGER.warning(
                "report scheduler: report_id=%s type=%s failed: %s",
                report_id,
                report_type,
                exc.detail,
            )
        except Exception as exc:
            errors += 1
            LOGGER.warning(
                "report scheduler: report_id=%s type=%s failed: %s",
                report_id,
                report_type,
                exc,
            )

    if ran > 0:
        try:
            await db.delete_old_report_runs(REPORT_RUN_RETENTION_DAYS)
        except Exception as exc:
            LOGGER.warning("report scheduler: retention cleanup failed: %s", exc)

    if ran > 0:
        increment_metric("reporting.scheduler.success")
    if errors > 0:
        increment_metric("reporting.scheduler.failed")
    if delivery_failed > 0:
        increment_metric("reporting.scheduler.delivery_failed")

    return {
        "enabled": True,
        "definitions_checked": len(definitions),
        "due": len(due_defs),
        "ran": ran,
        "errors": errors,
        "delivery_failed": delivery_failed,
    }


async def _report_scheduler_loop() -> None:
    """Background loop that runs due scheduled reports."""
    while True:
        try:
            await asyncio.sleep(REPORT_SCHEDULER_POLL_SECONDS)
            result = await _run_scheduled_reports_once()
            if result.get("ran", 0) > 0 or result.get("errors", 0) > 0:
                LOGGER.info(
                    "report scheduler: checked=%d due=%d ran=%d errors=%d",
                    int(result.get("definitions_checked", 0)),
                    int(result.get("due", 0)),
                    int(result.get("ran", 0)),
                    int(result.get("errors", 0)),
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("report scheduler loop failure: %s", redact_value(str(exc)))
            increment_metric("reporting.scheduler.failed")
            await asyncio.sleep(REPORT_SCHEDULER_POLL_SECONDS)


async def _build_network_doc_topology(
    group_id: int | None = None, *, visible_hosts: frozenset[int] | None = None
) -> dict:
    """Build lightweight topology graph data for documentation export.
    ``visible_hosts`` (object scope): only these hosts are inventory nodes;
    links of other hosts are left out and a neighbour outside the set shows
    as an external device. ``None``: every host."""
    links = await db.get_topology_links(group_id)
    if visible_hosts is not None:
        links = [ln for ln in links if ln.get("source_host_id") and int(ln["source_host_id"]) in visible_hosts]

    nodes_by_id: dict[str | int, dict] = {}
    edges: list[dict] = []

    source_host_ids = {int(link["source_host_id"]) for link in links if link.get("source_host_id")}
    target_host_ids = {int(link["target_host_id"]) for link in links if link.get("target_host_id")}
    all_host_ids = source_host_ids | target_host_ids

    if visible_hosts is not None:
        all_host_ids &= visible_hosts
    hosts = await db.get_hosts_by_ids(list(all_host_ids)) if all_host_ids else []
    host_ids = {int(h["id"]) for h in hosts}

    if group_id is not None:
        group_hosts = await db.get_hosts_for_group(group_id)
        for host in group_hosts:
            hid = int(host["id"])
            if hid not in host_ids:
                hosts.append(host)
                host_ids.add(hid)

    groups = await db.get_all_groups()
    group_name_map = {int(g["id"]): g["name"] for g in groups}

    for host in hosts:
        hid = int(host["id"])
        nodes_by_id[hid] = {
            "id": hid,
            "label": host.get("hostname") or f"host-{hid}",
            "ip": host.get("ip_address") or "",
            "device_type": host.get("device_type") or "",
            "group_name": group_name_map.get(int(host.get("group_id") or 0), ""),
            "in_inventory": True,
        }

    for link in links:
        source_id = int(link["source_host_id"])
        target_host_id = link.get("target_host_id")
        target_name = str(link.get("target_device_name") or "").strip()
        target_ip = str(link.get("target_ip") or "").strip()

        if target_host_id and int(target_host_id) in nodes_by_id:
            target_id: str | int = int(target_host_id)
        else:
            norm_name = target_name.lower().split(".")[0] if target_name else ""
            norm_ip = target_ip
            ext_key = f"ext_{norm_name}" if norm_name else f"ext_{norm_ip or 'unknown'}"
            target_id = ext_key
            if ext_key not in nodes_by_id:
                nodes_by_id[ext_key] = {
                    "id": ext_key,
                    "label": target_name or target_ip or "unknown",
                    "ip": target_ip,
                    "device_type": "unknown",
                    "group_name": "",
                    "in_inventory": False,
                }

        edges.append(
            {
                "id": int(link.get("id") or 0),
                "from": source_id,
                "to": target_id,
                "protocol": str(link.get("protocol") or "cdp").strip().lower(),
                "source_interface": str(link.get("source_interface") or "").strip(),
                "target_interface": str(link.get("target_interface") or "").strip(),
            }
        )

    return {"nodes": list(nodes_by_id.values()), "edges": edges}


def _protocol_color(protocol: str) -> str:
    if protocol == "lldp":
        return "#00a86b"
    if protocol == "ospf":
        return "#ff8f00"
    if protocol == "bgp":
        return "#6a1b9a"
    return "#0277bd"  # cdp/default


def _render_network_doc_svg(graph: dict, group_id: int | None = None) -> str:
    """Render a static SVG network diagram from topology nodes/edges."""
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []

    width = max(1200, min(2400, 700 + len(nodes) * 30))
    height = max(780, min(1600, 520 + len(nodes) * 22))

    title = "Plexus Network Documentation Diagram"
    subtitle = f"Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%SZ')}"
    if group_id is not None:
        subtitle = f"{subtitle}  |  Group ID: {group_id}"

    if not nodes:
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
  <rect width="100%" height="100%" fill="#f5f8fb"/>
  <text x="{width // 2}" y="{height // 2 - 20}" text-anchor="middle" font-family="Arial, sans-serif" font-size="28" fill="#1f2937">{_xml_escape(title)}</text>
  <text x="{width // 2}" y="{height // 2 + 18}" text-anchor="middle" font-family="Arial, sans-serif" font-size="16" fill="#6b7280">No topology nodes available for export.</text>
</svg>"""

    cx = width / 2
    cy = (height / 2) + 18
    radius = max(180.0, min(width, height) * 0.34)

    ordered_nodes = sorted(nodes, key=lambda n: str(n.get("label") or n.get("id")))
    positions: dict[str | int, tuple[float, float]] = {}
    total = len(ordered_nodes)

    if total == 1:
        only = ordered_nodes[0]
        positions[only["id"]] = (cx, cy)
    else:
        for idx, node in enumerate(ordered_nodes):
            angle = (2 * math.pi * idx / total) - (math.pi / 2)
            x = cx + radius * math.cos(angle)
            y = cy + radius * math.sin(angle)
            positions[node["id"]] = (x, y)

    edge_parts: list[str] = []
    edge_label_parts: list[str] = []
    for edge in edges:
        src = edge.get("from")
        dst = edge.get("to")
        if src not in positions or dst not in positions:
            continue
        x1, y1 = positions[src]
        x2, y2 = positions[dst]
        color = _protocol_color(str(edge.get("protocol") or ""))
        edge_parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{color}" stroke-width="2.2" stroke-opacity="0.85" />'
        )

        src_if = str(edge.get("source_interface") or "").strip()
        dst_if = str(edge.get("target_interface") or "").strip()
        iface_label = " -> ".join([part for part in (src_if, dst_if) if part])
        if iface_label:
            mx = (x1 + x2) / 2
            my = (y1 + y2) / 2
            edge_label_parts.append(
                f'<text x="{mx:.1f}" y="{my:.1f}" text-anchor="middle" '
                'font-family="Arial, sans-serif" font-size="10" fill="#334155" '
                'stroke="#ffffff" stroke-width="2" paint-order="stroke fill">'
                f"{_xml_escape(iface_label)}</text>"
            )

    node_parts: list[str] = []
    for node in ordered_nodes:
        x, y = positions[node["id"]]
        label = str(node.get("label") or node.get("id"))
        ip = str(node.get("ip") or "")
        group_name = str(node.get("group_name") or "")
        in_inventory = bool(node.get("in_inventory"))

        fill = "#2563eb" if in_inventory else "#64748b"
        stroke = "#1e40af" if in_inventory else "#334155"

        node_parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="24" fill="{fill}" stroke="{stroke}" stroke-width="2" />'
        )
        node_parts.append(
            f'<text x="{x:.1f}" y="{(y + 42):.1f}" text-anchor="middle" '
            'font-family="Arial, sans-serif" font-size="12" fill="#0f172a">'
            f"{_xml_escape(label)}</text>"
        )
        if ip:
            node_parts.append(
                f'<text x="{x:.1f}" y="{(y + 56):.1f}" text-anchor="middle" '
                'font-family="Arial, sans-serif" font-size="10" fill="#475569">'
                f"{_xml_escape(ip)}</text>"
            )
        if group_name:
            node_parts.append(
                f'<text x="{x:.1f}" y="{(y - 33):.1f}" text-anchor="middle" '
                'font-family="Arial, sans-serif" font-size="10" fill="#64748b">'
                f"{_xml_escape(group_name)}</text>"
            )

    legend = """
  <rect x="20" y="90" width="238" height="108" rx="8" fill="#ffffff" stroke="#d1d5db"/>
  <text x="32" y="112" font-family="Arial, sans-serif" font-size="12" fill="#0f172a">Protocol Legend</text>
  <line x1="32" y1="128" x2="62" y2="128" stroke="#0277bd" stroke-width="2.4"/><text x="72" y="132" font-family="Arial, sans-serif" font-size="11" fill="#334155">CDP/Default</text>
  <line x1="32" y1="146" x2="62" y2="146" stroke="#00a86b" stroke-width="2.4"/><text x="72" y="150" font-family="Arial, sans-serif" font-size="11" fill="#334155">LLDP</text>
  <line x1="32" y1="164" x2="62" y2="164" stroke="#ff8f00" stroke-width="2.4"/><text x="72" y="168" font-family="Arial, sans-serif" font-size="11" fill="#334155">OSPF</text>
  <line x1="32" y1="182" x2="62" y2="182" stroke="#6a1b9a" stroke-width="2.4"/><text x="72" y="186" font-family="Arial, sans-serif" font-size="11" fill="#334155">BGP</text>
"""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
  <rect width="100%" height="100%" fill="#f5f8fb"/>
  <text x="{width // 2}" y="34" text-anchor="middle" font-family="Arial, sans-serif" font-size="24" fill="#0f172a">{_xml_escape(title)}</text>
  <text x="{width // 2}" y="56" text-anchor="middle" font-family="Arial, sans-serif" font-size="12" fill="#64748b">{_xml_escape(subtitle)}</text>
  {legend}
  <g id="edges">
    {"".join(edge_parts)}
  </g>
  <g id="edge-labels">
    {"".join(edge_label_parts)}
  </g>
  <g id="nodes">
    {"".join(node_parts)}
  </g>
</svg>"""


def _drawio_cell_id(raw_id: str | int, used: set[str]) -> str:
    base = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw_id or "node")).strip("_")
    if not base:
        base = "node"
    candidate = f"n_{base}"
    suffix = 2
    while candidate in used:
        candidate = f"n_{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _drawio_value(lines: list[str]) -> str:
    """A cell label. The cells are styled ``html=1``, so draw.io reads the
    value as HTML once the XML attribute is decoded: each line (device and
    interface names a neighbour can advertise) is escaped as text here and
    only the line break is markup."""
    clean = [_xml_escape(str(line or "").strip()) for line in lines if str(line or "").strip()]
    return "<br/>".join(clean)


def _xml_attr_escape(text: str) -> str:
    return _xml_escape(str(text or ""), {'"': "&quot;", "'": "&apos;"})


def _render_network_doc_drawio(graph: dict, group_id: int | None = None) -> str:
    """Render a draw.io (.drawio) topology document from network graph data."""
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []

    width = max(1400, min(2800, 860 + len(nodes) * 38))
    height = max(900, min(1900, 620 + len(nodes) * 26))

    title = "Plexus Network Documentation Topology"
    subtitle = f"Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%SZ')}"
    if group_id is not None:
        subtitle = f"{subtitle} | Group ID: {group_id}"

    graph_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<mxfile host="Plexus" modified="{}" agent="Plexus" version="20.8.16">'.format(
            datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        ),
        '  <diagram id="plexus-network-doc" name="Network Topology">',
        '    <mxGraphModel dx="1264" dy="776" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="1600" pageHeight="1200" math="0" shadow="0">',
        "      <root>",
        '        <mxCell id="0" />',
        '        <mxCell id="1" parent="0" />',
    ]

    graph_lines.append(
        f'        <mxCell id="title_cell" value="{_xml_attr_escape(title)}" style="text;html=1;strokeColor=none;fillColor=none;align=center;verticalAlign=middle;fontStyle=1;fontSize=22;fontColor=#0f172a;" vertex="1" parent="1">'
    )
    graph_lines.append('          <mxGeometry x="480" y="16" width="640" height="30" as="geometry" />')
    graph_lines.append("        </mxCell>")

    graph_lines.append(
        f'        <mxCell id="subtitle_cell" value="{_xml_attr_escape(subtitle)}" style="text;html=1;strokeColor=none;fillColor=none;align=center;verticalAlign=middle;fontSize=12;fontColor=#475569;" vertex="1" parent="1">'
    )
    graph_lines.append('          <mxGeometry x="420" y="46" width="760" height="22" as="geometry" />')
    graph_lines.append("        </mxCell>")

    if not nodes:
        graph_lines.append(
            '        <mxCell id="empty_state" value="No topology nodes available for export." style="rounded=1;whiteSpace=wrap;html=1;align=center;verticalAlign=middle;strokeColor=#cbd5e1;fillColor=#f8fafc;fontColor=#334155;fontSize=14;" vertex="1" parent="1">'
        )
        graph_lines.append('          <mxGeometry x="460" y="330" width="680" height="80" as="geometry" />')
        graph_lines.append("        </mxCell>")
    else:
        cx = width / 2
        cy = (height / 2) + 30
        radius = max(220.0, min(width, height) * 0.34)

        ordered_nodes = sorted(nodes, key=lambda n: str(n.get("label") or n.get("id")))
        positions: dict[str | int, tuple[float, float]] = {}
        total = len(ordered_nodes)

        if total == 1:
            only = ordered_nodes[0]
            positions[only["id"]] = (cx, cy)
        else:
            for idx, node in enumerate(ordered_nodes):
                angle = (2 * math.pi * idx / total) - (math.pi / 2)
                positions[node["id"]] = (
                    cx + radius * math.cos(angle),
                    cy + radius * math.sin(angle),
                )

        used_ids: set[str] = set()
        node_cell_ids: dict[str | int, str] = {}
        for node in ordered_nodes:
            node_cell_ids[node["id"]] = _drawio_cell_id(node.get("id") or "node", used_ids)

        for node in ordered_nodes:
            x, y = positions[node["id"]]
            label = str(node.get("label") or node.get("id"))
            ip = str(node.get("ip") or "")
            group_name = str(node.get("group_name") or "")
            in_inventory = bool(node.get("in_inventory"))
            value = _drawio_value([label, ip, f"Group: {group_name}" if group_name else ""])

            fill = "#dbeafe" if in_inventory else "#e2e8f0"
            stroke = "#1d4ed8" if in_inventory else "#475569"
            text = "#0f172a"
            style = (
                "rounded=1;whiteSpace=wrap;html=1;align=center;verticalAlign=middle;"
                f"strokeColor={stroke};fillColor={fill};fontColor={text};fontSize=11;"
            )
            node_id = node_cell_ids[node["id"]]
            graph_lines.append(
                f'        <mxCell id="{node_id}" value="{_xml_attr_escape(value)}" style="{style}" vertex="1" parent="1">'
            )
            graph_lines.append(
                f'          <mxGeometry x="{x - 80:.1f}" y="{y - 26:.1f}" width="160" height="52" as="geometry" />'
            )
            graph_lines.append("        </mxCell>")

        edge_counter = 1
        for edge in edges:
            src = edge.get("from")
            dst = edge.get("to")
            src_cell = node_cell_ids.get(src)
            dst_cell = node_cell_ids.get(dst)
            if not src_cell or not dst_cell:
                continue
            src_if = str(edge.get("source_interface") or "").strip()
            dst_if = str(edge.get("target_interface") or "").strip()
            proto = str(edge.get("protocol") or "").strip().upper()
            iface = " -> ".join([part for part in (src_if, dst_if) if part])
            value = _drawio_value([iface, proto])
            color = _protocol_color(str(edge.get("protocol") or ""))
            edge_style = (
                "edgeStyle=orthogonalEdgeStyle;rounded=0;orthogonalLoop=1;jettySize=auto;"
                f"html=1;strokeColor={color};fontSize=10;labelBackgroundColor=#ffffff;"
            )
            graph_lines.append(
                f'        <mxCell id="e_{edge_counter}" value="{_xml_attr_escape(value)}" style="{edge_style}" edge="1" parent="1" source="{src_cell}" target="{dst_cell}">'
            )
            graph_lines.append('          <mxGeometry relative="1" as="geometry" />')
            graph_lines.append("        </mxCell>")
            edge_counter += 1

    graph_lines.extend(
        [
            "      </root>",
            "    </mxGraphModel>",
            "  </diagram>",
            "</mxfile>",
        ]
    )
    return "\n".join(graph_lines)


def _pdf_escape(text: str) -> str:
    return str(text or "").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _rows_to_network_doc_lines(rows: list[dict], group_id: int | None = None) -> list[str]:
    """Convert network documentation rows into printable text lines."""
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%SZ")
    lines: list[str] = [
        "Plexus Network Documentation Report",
        f"Generated: {generated}",
        f"Scope: {'All Groups' if group_id is None else f'Group ID {group_id}'}",
        "",
    ]

    summary = next((r for r in rows if str(r.get("section")) == "summary"), None)
    if summary:
        lines.append("Summary")
        lines.append(f"  {summary.get('details', '')}")
        lines.append("")

    inventory = [r for r in rows if str(r.get("section")) == "inventory"]
    lines.append(f"Inventory ({len(inventory)})")
    for r in inventory:
        lines.append(
            f"  {r.get('hostname', '')} [{r.get('ip_address', '')}] "
            f"group={r.get('group_name', '')} type={r.get('device_type', '')} "
            f"status={r.get('status', '')}"
        )
    lines.append("")

    links = [r for r in rows if str(r.get("section")) == "topology_link"]
    lines.append(f"Topology Links ({len(links)})")
    for r in links:
        details = f" | {r.get('details')}" if r.get("details") else ""
        lines.append(
            f"  {r.get('source_hostname', '')}:{r.get('source_interface', '')} -> "
            f"{r.get('target_device_name', '')}:{r.get('target_interface', '')} "
            f"proto={r.get('protocol', '')}{details}"
        )
    lines.append("")

    subnets = [r for r in rows if str(r.get("section")) == "ip_plan"]
    lines.append(f"IP Plan ({len(subnets)} subnets)")
    for r in subnets:
        lines.append(f"  {r.get('subnet', '')} hosts={r.get('subnet_host_count', 0)} groups={r.get('group_name', '')}")
        if r.get("details"):
            lines.append(f"    {r.get('details')}")
    lines.append("")

    vlans = [r for r in rows if str(r.get("section")) == "vlan_map"]
    lines.append(f"VLAN Map ({len(vlans)})")
    for r in vlans:
        lines.append(
            f"  VLAN {r.get('vlan_id', '')}: devices={r.get('vlan_device_count', 0)} "
            f"mac_entries={r.get('mac_entry_count', 0)}"
        )
        if r.get("details"):
            lines.append(f"    {r.get('details')}")
    lines.append("")

    circuits = [r for r in rows if str(r.get("section")) == "circuit_map"]
    if circuits:
        lines.append(f"Circuit Map ({len(circuits)})")
        for r in circuits:
            lines.append(
                f"  {r.get('circuit_name', '')} customer={r.get('circuit_customer', '')} "
                f"host={r.get('hostname', '')} if={r.get('circuit_if_name', '')} "
                f"commit={r.get('circuit_commit_mbps', '')} Mbps"
            )
            if r.get("details"):
                lines.append(f"    {r.get('details')}")
        lines.append("")

    return lines


def _render_text_pdf(title: str, lines: list[str]) -> bytes:
    """Render a minimal multi-page PDF containing monospaced text."""
    page_width = 595
    page_height = 842
    left = 40
    top = 800
    line_height = 12
    max_lines_per_page = 58

    all_lines = [title, ""] + [str(line) for line in lines]
    if not all_lines:
        all_lines = [title]

    chunks = [all_lines[i : i + max_lines_per_page] for i in range(0, len(all_lines), max_lines_per_page)]

    page_count = len(chunks)
    font_obj = 3 + page_count * 2
    objects: dict[int, bytes] = {}

    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join([f"{3 + idx * 2} 0 R" for idx in range(page_count)])
    objects[2] = f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode("ascii")

    for idx, page_lines in enumerate(chunks):
        page_obj = 3 + idx * 2
        content_obj = 4 + idx * 2

        stream_cmds = [
            "BT",
            "/F1 10 Tf",
            f"{line_height} TL",
            f"{left} {top} Td",
        ]
        for line in page_lines:
            stream_cmds.append(f"({_pdf_escape(line)}) Tj")
            stream_cmds.append("T*")
        stream_cmds.append("ET")

        stream = ("\n".join(stream_cmds) + "\n").encode("utf-8")
        objects[content_obj] = f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
        objects[page_obj] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_width} {page_height}] "
            f"/Resources << /Font << /F1 {font_obj} 0 R >> >> "
            f"/Contents {content_obj} 0 R >>"
        ).encode("ascii")

    objects[font_obj] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>"

    max_obj = max(objects.keys())
    out = bytearray()
    out.extend(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0] * (max_obj + 1)
    for obj_num in range(1, max_obj + 1):
        offsets[obj_num] = len(out)
        out.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        out.extend(objects[obj_num])
        out.extend(b"\nendobj\n")

    xref_offset = len(out)
    out.extend(f"xref\n0 {max_obj + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for obj_num in range(1, max_obj + 1):
        out.extend(f"{offsets[obj_num]:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {max_obj + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _render_network_doc_pdf(rows: list[dict], group_id: int | None = None) -> bytes:
    lines = _rows_to_network_doc_lines(rows, group_id=group_id)
    return _render_text_pdf("Plexus Network Documentation", lines)


@router.post("/api/reports/generate")
@scoped("report")
async def generate_report(body: dict, request: Request):
    """Generate a report and return results as JSON."""
    report_type = str(body.get("report_type", "availability")).strip().lower()
    params = body.get("parameters", {})
    if not isinstance(params, dict):
        params = {}
    persist_artifacts = bool(body.get("persist_artifacts", report_type == "network_documentation"))
    visible_hosts = await _report_scope(request, report_type, params)
    if visible_hosts is not None and body.get("report_id") is not None:
        report_id = _int_or_none(body.get("report_id"))
        definition = await db.get_report_definition(report_id) if report_id is not None else None
        await require_row(request, "report_definition", _scope_keys(definition))

    return await _execute_report_run(
        report_id=body.get("report_id"),
        report_type=report_type,
        params=params,
        persist_artifacts=persist_artifacts,
        include_rows=True,
        visible_hosts=visible_hosts,
    )


# ── CSV Export ───────────────────────────────────────────────────────────────


def _rows_to_csv(rows: list[dict]) -> str:
    if not rows:
        return ""
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=rows[0].keys())
    writer.writeheader()
    writer.writerows(csv_text_row(row) for row in rows)
    return output.getvalue()


def _csv_download_response(csv_data: str, file_name: str) -> Response:
    """Build a CSV download response with explicit content length."""
    payload = csv_data.encode("utf-8")
    safe_name = os.path.basename(str(file_name or "report.csv")) or "report.csv"
    return Response(
        content=payload,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename={safe_name}",
            "Content-Length": str(len(payload)),
        },
    )


@router.get("/api/reports/export/availability")
@scoped("report")
async def export_availability_csv(
    request: Request,
    group_id: int | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=MAX_REPORT_DAYS),
):
    await _report_scope(request, "availability", {"group_id": group_id})
    rows = await db.generate_availability_report_data(group_id, days)
    csv_data = await asyncio.to_thread(_rows_to_csv, rows)
    return _csv_download_response(csv_data, "availability_report.csv")


@router.get("/api/reports/export/compliance")
@scoped("report")
async def export_compliance_csv(
    request: Request,
    group_id: int | None = Query(default=None),
):
    await _report_scope(request, "compliance", {"group_id": group_id})
    rows = await db.generate_compliance_report_data(group_id)
    csv_data = await asyncio.to_thread(_rows_to_csv, rows)
    return _csv_download_response(csv_data, "compliance_report.csv")


@router.get("/api/reports/export/interface")
@scoped("report")
async def export_interface_csv(
    request: Request,
    host_id: int | None = Query(default=None),
    group_id: int | None = Query(default=None),
    days: int = Query(default=1, ge=1, le=MAX_REPORT_DAYS),
):
    await _report_scope(request, "interface", {"group_id": group_id, "host_id": host_id})
    rows = await db.generate_interface_report_data(host_id, group_id, days)
    csv_data = await asyncio.to_thread(_rows_to_csv, rows)
    return _csv_download_response(csv_data, "interface_report.csv")


@router.get("/api/reports/export/network_documentation")
@scoped("report")
async def export_network_documentation_csv(
    request: Request,
    group_id: int | None = Query(default=None),
):
    await _report_scope(request, "network_documentation", {"group_id": group_id})
    rows = await db.generate_network_documentation_report_data(group_id)
    csv_data = await asyncio.to_thread(_rows_to_csv, rows)
    return _csv_download_response(csv_data, "network_documentation_report.csv")


@router.get("/api/reports/export/network_documentation.svg")
@scoped("report")
async def export_network_documentation_svg(
    group_id: int | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
):
    visible_hosts = await _report_scope(request, "network_documentation", {"group_id": group_id})
    try:
        graph = await _build_network_doc_topology(group_id, visible_hosts=visible_hosts)
        svg = await asyncio.to_thread(_render_network_doc_svg, graph, group_id)
        payload = svg.encode("utf-8")
        return Response(
            content=payload,
            media_type="image/svg+xml",
            headers={
                "Content-Disposition": "attachment; filename=network_documentation_topology.svg",
                "Content-Length": str(len(payload)),
            },
        )
    except Exception as exc:
        if client_error_for(exc) is not None:
            raise  # the caller's mistake: answered as one, not logged as a failure
        LOGGER.error("Network documentation SVG export failed: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to export network documentation SVG")


@router.get("/api/reports/export/network_documentation.drawio")
@scoped("report")
async def export_network_documentation_drawio(
    group_id: int | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
):
    visible_hosts = await _report_scope(request, "network_documentation", {"group_id": group_id})
    try:
        graph = await _build_network_doc_topology(group_id, visible_hosts=visible_hosts)
        drawio_xml = await asyncio.to_thread(_render_network_doc_drawio, graph, group_id)
        payload = drawio_xml.encode("utf-8")
        return Response(
            content=payload,
            media_type="application/vnd.jgraph.mxfile",
            headers={
                "Content-Disposition": "attachment; filename=network_documentation_topology.drawio",
                "Content-Length": str(len(payload)),
            },
        )
    except Exception as exc:
        if client_error_for(exc) is not None:
            raise  # the caller's mistake: answered as one, not logged as a failure
        LOGGER.error("Network documentation draw.io export failed: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to export network documentation draw.io")


@router.get("/api/reports/export/network_documentation.pdf")
@scoped("report")
async def export_network_documentation_pdf(
    group_id: int | None = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
):
    await _report_scope(request, "network_documentation", {"group_id": group_id})
    try:
        rows = await db.generate_network_documentation_report_data(group_id)
        pdf_bytes = await asyncio.to_thread(_render_network_doc_pdf, rows, group_id=group_id)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": "attachment; filename=network_documentation_report.pdf",
                "Content-Length": str(len(pdf_bytes)),
            },
        )
    except Exception as exc:
        if client_error_for(exc) is not None:
            raise  # the caller's mistake: answered as one, not logged as a failure
        LOGGER.error("Network documentation PDF export failed: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to export network documentation PDF")


def _render_tabular_pdf(title: str, rows: list[dict]) -> bytes:
    """Render a simple tabular PDF for capacity-planning audiences."""
    if not rows:
        return _render_text_pdf(title, ["(no data)"])
    columns = list(rows[0].keys())
    widths = {c: max(len(c), 4) for c in columns}
    for r in rows:
        for c in columns:
            v = r.get(c)
            widths[c] = max(widths[c], len("" if v is None else str(v)))
    for c in columns:
        widths[c] = min(widths[c], 24)
    header = "  ".join(c[: widths[c]].ljust(widths[c]) for c in columns)
    sep = "  ".join("-" * widths[c] for c in columns)
    lines = [header, sep]
    for r in rows:
        cells = []
        for c in columns:
            v = r.get(c)
            s = "" if v is None else str(v)
            if len(s) > widths[c]:
                s = s[: widths[c] - 1] + "…"
            cells.append(s.ljust(widths[c]))
        lines.append("  ".join(cells))
    return _render_text_pdf(title, lines)


@router.get("/api/reports/export/ipam_utilization")
@scoped("refused")
async def export_ipam_utilization_csv(
    request: Request,
    vrf_name: str | None = Query(default=None),
    threshold_pct: float = Query(default=0.0),
):
    await _report_scope(request, "ipam_utilization", {})
    rows = await db.generate_ipam_utilization_report_data(vrf_name=vrf_name, threshold_pct=threshold_pct)
    return _csv_download_response(await asyncio.to_thread(_rows_to_csv, rows), "ipam_utilization_report.csv")


@router.get("/api/reports/export/ipam_utilization.pdf")
@scoped("refused")
async def export_ipam_utilization_pdf(
    request: Request,
    vrf_name: str | None = Query(default=None),
    threshold_pct: float = Query(default=0.0),
):
    await _report_scope(request, "ipam_utilization", {})
    rows = await db.generate_ipam_utilization_report_data(vrf_name=vrf_name, threshold_pct=threshold_pct)
    pdf_bytes = await asyncio.to_thread(_render_tabular_pdf, "Plexus IPAM Subnet Utilization", rows)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "attachment; filename=ipam_utilization_report.pdf",
            "Content-Length": str(len(pdf_bytes)),
        },
    )


@router.get("/api/reports/export/ipam_forecast")
@scoped("refused")
async def export_ipam_forecast_csv(
    request: Request,
    vrf_name: str | None = Query(default=None),
    lookback_days: int = Query(default=30, ge=1, le=MAX_REPORT_DAYS),
    target_pct: float = Query(default=90.0),
    min_points: int = Query(default=2),
):
    await _report_scope(request, "ipam_forecast", {})
    rows = await db.generate_ipam_forecast_report_data(
        vrf_name=vrf_name,
        lookback_days=lookback_days,
        target_pct=target_pct,
        min_points=min_points,
    )
    return _csv_download_response(await asyncio.to_thread(_rows_to_csv, rows), "ipam_forecast_report.csv")


@router.get("/api/reports/export/ipam_forecast.pdf")
@scoped("refused")
async def export_ipam_forecast_pdf(
    request: Request,
    vrf_name: str | None = Query(default=None),
    lookback_days: int = Query(default=30, ge=1, le=MAX_REPORT_DAYS),
    target_pct: float = Query(default=90.0),
    min_points: int = Query(default=2),
):
    await _report_scope(request, "ipam_forecast", {})
    rows = await db.generate_ipam_forecast_report_data(
        vrf_name=vrf_name,
        lookback_days=lookback_days,
        target_pct=target_pct,
        min_points=min_points,
    )
    pdf_bytes = await asyncio.to_thread(_render_tabular_pdf, "Plexus IPAM Exhaustion Forecast", rows)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "attachment; filename=ipam_forecast_report.pdf",
            "Content-Length": str(len(pdf_bytes)),
        },
    )


@router.get("/api/reports/export/ipam_history")
@scoped("refused")
async def export_ipam_history_csv(
    request: Request,
    address: str | None = Query(default=None),
    hostname: str | None = Query(default=None),
    vrf_name: str | None = Query(default=None),
    days: int = Query(default=90, ge=1, le=MAX_REPORT_DAYS),
    limit: int = Query(default=1000, ge=1, le=10000),
):
    await _report_scope(request, "ipam_history", {})
    rows = await db.generate_ipam_history_report_data(
        address=address,
        hostname=hostname,
        vrf_name=vrf_name,
        days=days,
        limit=limit,
    )
    return _csv_download_response(await asyncio.to_thread(_rows_to_csv, rows), "ipam_history_report.csv")


@router.get("/api/reports/runs/{run_id}")
@scoped("report_run")
async def get_report_run_detail(run_id: int, request: Request):
    return await _report_run(request, run_id)


@router.get("/api/reports/runs/{run_id}/artifacts")
@scoped("report_run")
async def list_report_run_artifacts(
    run_id: int,
    limit: int = Query(default=20, ge=1, le=200),
    request: Request = None,  # type: ignore[assignment]
):
    await _report_run(request, run_id)
    artifacts = await db.get_report_artifacts(run_id, limit=limit)
    return {"artifacts": artifacts}


@router.get("/api/reports/artifacts/{artifact_id}")
@scoped("report_run")
async def download_report_artifact(artifact_id: int, request: Request = None):  # type: ignore[assignment]
    artifact = await db.get_report_artifact(artifact_id)
    if not artifact:
        raise HTTPException(status_code=404, detail="Report artifact not found")
    if (await request_scope(request)).restricted:
        run = _scope_keys(await db.get_report_run(int(artifact["run_id"])))
        await require_row(request, "report_run", run, not_found="Report artifact not found")
    file_name = str(artifact.get("file_name") or f"artifact_{artifact_id}.txt").strip()
    safe_name = os.path.basename(file_name) or f"artifact_{artifact_id}.txt"
    media_type = str(artifact.get("media_type") or "application/octet-stream")
    blob = artifact.get("content_blob")
    if isinstance(blob, memoryview):
        blob = blob.tobytes()
    if isinstance(blob, (bytes, bytearray)) and len(blob) > 0:
        content: bytes | str = bytes(blob)
        content_len = len(content)
    else:
        content = str(artifact.get("content_text") or "")
        content_len = len(content.encode("utf-8"))
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename={safe_name}",
            "Content-Length": str(content_len),
        },
    )


@router.get("/api/reports/runs/{run_id}/csv")
@scoped("report_run")
async def export_report_run_csv(run_id: int, request: Request):
    """Export a previously-generated report run as CSV."""
    run = await _report_run(request, run_id)

    artifacts = await db.get_report_artifacts(run_id, limit=50)
    csv_artifact = next((a for a in artifacts if str(a.get("artifact_type")) == "csv"), None)
    if csv_artifact:
        full = await db.get_report_artifact(int(csv_artifact["id"]))
        if full:
            blob = full.get("content_blob")
            if isinstance(blob, memoryview):
                blob = blob.tobytes()
            if isinstance(blob, (bytes, bytearray)) and len(blob) > 0:
                payload: str | bytes = bytes(blob)
            else:
                payload = str(full.get("content_text") or "")
            return Response(
                content=payload,
                media_type=str(full.get("media_type") or "text/csv"),
                headers={
                    "Content-Disposition": f"attachment; filename={os.path.basename(str(full.get('file_name') or f'report_{run_id}.csv'))}",
                    "Content-Length": str(
                        len(payload if isinstance(payload, (bytes, bytearray)) else str(payload).encode("utf-8"))
                    ),
                },
            )

    csv_data = await asyncio.to_thread(_result_json_to_csv, run.get("result_json", "[]"))
    return _csv_download_response(csv_data, f"report_{run_id}.csv")


def _result_json_to_csv(result_json: str) -> str:
    """A report run's stored ``result_json`` (a list of rows) as CSV; an
    unreadable or non-list result is an empty CSV. Parsed and written in one
    worker thread: a run of several MB takes tens of ms to parse alone."""
    try:
        rows = json.loads(result_json)
    except Exception:
        rows = []
    if not isinstance(rows, list):
        rows = []
    return _rows_to_csv(rows)


# ── Custom OID Profiles Routes ──────────────────────────────────────────────


class OidProfileCreate(BaseModel):
    name: str
    vendor: str = ""
    device_type: str = ""
    description: str = ""
    oids_json: str = "[]"
    host_ids: list[int] = Field(default_factory=list)
    group_ids: list[int] = Field(default_factory=list)


class OidProfileUpdate(BaseModel):
    name: str | None = None
    vendor: str | None = None
    device_type: str | None = None
    description: str | None = None
    oids_json: str | None = None
    host_ids: list[int] | None = None
    group_ids: list[int] | None = None


async def _checked_oids_json(oids_json: str) -> str:
    """A profile's ``oids_json`` as it is stored (names of uploaded MIB
    objects resolved, then validated and normalized by
    ``custom_oids.parse_entries``); HTTP 400 with the reason when it is
    not valid. Profiles no longer take ``is_default``: what a profile
    applies to is its hosts and groups, its device type, else its vendor,
    else every host."""
    try:
        resolved = await custom_oids.resolve_names(oids_json)
        return custom_oids.entries_json(custom_oids.parse_entries(resolved))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


async def _checked_ids(ids: list[int] | None, what: str) -> str | None:
    """Assigned host or group ids as the JSON that is stored; 400 for one
    that is not a host / group."""
    if ids is None:
        return None
    try:
        clean = custom_oids.parse_ids(ids, what)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    for item_id in clean:
        found = await (db.get_host(item_id) if what == "host_ids" else db.get_group(item_id))
        if not found:
            raise HTTPException(
                status_code=400,
                detail=f"{what}: {item_id} is not {'a host' if what == 'host_ids' else 'an inventory group'}",
            )
    return json.dumps(clean)


def _profile_out(profile: dict) -> dict:
    """A stored profile with its assignment as lists."""
    out = dict(profile)
    for column, key in (("host_ids_json", "host_ids"), ("group_ids_json", "group_ids")):
        try:
            out[key] = json.loads(out.pop(column, None) or "[]")
        except ValueError:
            out[key] = []
    return out


async def confine_assignments(items: list[dict], request: Request) -> list[dict]:
    """OID profiles or REST pollers (``host_ids`` / ``group_ids`` as lists)
    as the caller may see them: one assigned only to devices and groups out
    of the caller's object scope is left out, and the others name just the
    targets in scope. One assigned to nothing names no target and stays.
    ``last_status`` (a REST poller's) is dropped when a target was left out:
    it may be about that device."""
    hosts = await readable_host_ids(request)
    if hosts is None:
        return items
    groups = (await request_scope(request)).read_groups
    visible = []
    for item in items:
        host_ids = [i for i in item["host_ids"] if i in hosts]
        group_ids = [i for i in item["group_ids"] if i in groups]
        assigned = len(item["host_ids"]) + len(item["group_ids"])
        if assigned and not host_ids and not group_ids:
            continue
        item = {**item, "host_ids": host_ids, "group_ids": group_ids}
        if "last_status" in item and len(host_ids) + len(group_ids) < assigned:
            item["last_status"] = None
        visible.append(item)
    return visible


def _checked_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Profile name is required")
    return name


@oid_profiles_router.get("/api/oid-profiles")
@scoped("list")
async def list_oid_profiles(request: Request, vendor: str | None = Query(default=None)):
    profiles = [_profile_out(p) for p in await db.get_custom_oid_profiles(vendor)]
    return {"profiles": await confine_assignments(profiles, request)}


@oid_profiles_router.get("/api/oid-profiles/{profile_id}")
@scoped("assignment")
async def get_oid_profile(profile_id: int, request: Request):
    profile = await db.get_custom_oid_profile(profile_id)
    visible = await confine_assignments([_profile_out(profile)], request) if profile else []
    if not visible:
        raise HTTPException(status_code=404, detail="OID profile not found")
    return visible[0]


@oid_profiles_admin_router.post("/api/oid-profiles", status_code=201)
async def create_oid_profile(payload: OidProfileCreate, request: Request):
    name = _checked_name(payload.name)
    oids_json = await _checked_oids_json(payload.oids_json)
    host_ids_json = await _checked_ids(payload.host_ids, "host_ids") or "[]"
    group_ids_json = await _checked_ids(payload.group_ids, "group_ids") or "[]"
    owner = _session_user(request)
    profile = await db.create_custom_oid_profile(
        name=name,
        vendor=payload.vendor.strip(),
        device_type=payload.device_type.strip(),
        description=payload.description,
        oids_json=oids_json,
        created_by=owner,
        host_ids_json=host_ids_json,
        group_ids_json=group_ids_json,
    )
    custom_oids.clear_cache()
    await _audit(
        "monitoring",
        "oid_profile.created",
        user=owner,
        detail=f"id={profile.get('id')} name={name}",
        correlation_id=_corr_id(request),
    )
    return _profile_out(profile)


@oid_profiles_admin_router.put("/api/oid-profiles/{profile_id}")
async def update_oid_profile(profile_id: int, payload: OidProfileUpdate, request: Request):
    updated = await db.update_custom_oid_profile(
        profile_id,
        name=_checked_name(payload.name) if payload.name is not None else None,
        vendor=payload.vendor.strip() if payload.vendor is not None else None,
        device_type=payload.device_type.strip() if payload.device_type is not None else None,
        description=payload.description,
        oids_json=await _checked_oids_json(payload.oids_json) if payload.oids_json is not None else None,
        host_ids_json=await _checked_ids(payload.host_ids, "host_ids"),
        group_ids_json=await _checked_ids(payload.group_ids, "group_ids"),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="OID profile not found")
    await custom_oids.prune_values()
    await _audit(
        "monitoring",
        "oid_profile.updated",
        user=_session_user(request),
        detail=f"id={profile_id}",
        correlation_id=_corr_id(request),
    )
    return _profile_out(updated)


@oid_profiles_admin_router.delete("/api/oid-profiles/{profile_id}")
async def delete_oid_profile(profile_id: int, request: Request):
    deleted = await db.delete_custom_oid_profile(profile_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="OID profile not found")
    await custom_oids.prune_values()
    await _audit(
        "monitoring",
        "oid_profile.deleted",
        user=_session_user(request),
        detail=f"id={profile_id}",
        correlation_id=_corr_id(request),
    )
    return {"status": "deleted"}


# ── Custom pollers: the SNMP walk tool, uploaded MIBs, latest values ────────


class OidWalkRequest(BaseModel):
    host_id: int
    oid: str = Field(min_length=1, max_length=300)
    max_rows: int = Field(default=200, ge=1, le=1000)


@oid_profiles_admin_router.post("/api/oid-profiles/walk")
async def walk_oid(payload: OidWalkRequest, request: Request):
    """Walk an OID subtree of a host from this server, with the host's
    effective SNMP settings, so an OID to poll can be found: each row's
    OID, value, and the name of the uploaded MIB object it is (an enum's
    name too). The OID may be a name of an uploaded MIB object. Admin only,
    as the profiles' writes: it sends the stored SNMP credentials."""
    from netcontrol import snmp_mibs
    from netcontrol.routes import state
    from netcontrol.routes.snmp import PYSMNP_AVAILABLE, _snmp_str, _snmp_walk

    host = await db.get_host(payload.host_id)
    if not host:
        raise HTTPException(status_code=404, detail="Host not found")
    address = str(host.get("ip_address") or "").strip()
    if not address:
        raise HTTPException(status_code=409, detail="Host has no IP address")
    base = payload.oid.strip()
    if not re.fullmatch(r"\.?[0-2](?:\.\d{1,10}){0,127}", base):
        found = await snmp_mibs.resolve_name(base)
        if found is None:
            raise HTTPException(status_code=400, detail="oid must be a dotted numeric OID or a name of an uploaded MIB")
        base = found["oid"]
    base = base.lstrip(".")
    snmp_cfg = state._resolve_host_snmp_config(host)
    if not PYSMNP_AVAILABLE or not snmp_cfg.get("enabled"):
        raise HTTPException(
            status_code=409, detail="SNMP is not enabled for this host (its own profile or its group's)"
        )
    try:
        rows, error = await _snmp_walk(address, 5.0, snmp_cfg, base, max_rows=payload.max_rows, return_errors=True)
    except Exception as exc:
        LOGGER.warning("oid walk of host_id=%s failed: %s", payload.host_id, type(exc).__name__)
        raise HTTPException(
            status_code=502, detail="The walk failed - check SNMP credentials and connectivity."
        ) from None
    cat = await snmp_mibs.catalog()
    out = []
    for oid, raw in rows.items():
        oid = str(oid).lstrip(".")
        value = _snmp_str(raw)
        enums = snmp_mibs.enums_of(oid, cat)
        out.append(
            {
                "oid": oid,
                "value": value[:512],
                "name": snmp_mibs.name_of(oid, cat),
                "enum": enums.get(value, "") if enums else "",
            }
        )
    await _audit(
        "monitoring",
        "oid_profile.walk",
        user=_session_user(request),
        detail=f"host_id={payload.host_id} oid={base} rows={len(out)}",
        correlation_id=_corr_id(request),
    )
    return {
        "host_id": payload.host_id,
        "oid": base,
        "rows": out,
        "truncated": len(rows) >= payload.max_rows,
        "error": "The device did not answer the whole walk (timeout or SNMP error)" if error else "",
    }


class MibUpload(BaseModel):
    filename: str = Field(default="", max_length=200)
    content: str = Field(min_length=1, max_length=2 * 1024 * 1024)


@oid_profiles_router.get("/api/snmp-mibs")
@scope_exempt("fleet-wide MIB catalogue; holds no host data")
async def list_snmp_mibs():
    return {"mibs": await db.list_snmp_mibs()}


@oid_profiles_router.get("/api/snmp-mibs/objects")
@scope_exempt("fleet-wide MIB catalogue; holds no host data")
async def search_snmp_mib_objects(
    q: str = Query(default="", max_length=200), limit: int = Query(default=50, ge=1, le=200)
):
    from netcontrol import snmp_mibs

    return {"objects": snmp_mibs.search_rows(await db.search_snmp_mib_objects(q, limit))}


@oid_profiles_admin_router.post("/api/snmp-mibs", status_code=201)
async def upload_snmp_mib(payload: MibUpload, request: Request):
    """Read an uploaded MIB module and store its objects by name (an upload
    of the same module replaces it). 400 with the reason for a file that is
    not a module this parser reads."""
    from netcontrol import snmp_mibs

    try:
        # Off the event loop: a large module takes a while to read.
        parsed = await asyncio.to_thread(snmp_mibs.parse_mib, payload.content, await snmp_mibs.known_names())
    except snmp_mibs.MibError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    filename = os.path.basename(payload.filename.replace("\\", "/"))[:200]
    saved = await db.save_snmp_mib(
        parsed.module,
        filename,
        snmp_mibs.object_rows(parsed),
        ", ".join(parsed.unresolved)[:2000],
        _session_user(request),
    )
    snmp_mibs.clear_cache()
    await _audit(
        "monitoring",
        "snmp_mib.uploaded",
        user=_session_user(request),
        detail=f"module={parsed.module} objects={len(parsed.objects)}",
        correlation_id=_corr_id(request),
    )
    return {**saved, "unresolved": parsed.unresolved}


@oid_profiles_admin_router.delete("/api/snmp-mibs/{mib_id}")
async def delete_snmp_mib(mib_id: int, request: Request):
    from netcontrol import snmp_mibs

    if not await db.delete_snmp_mib(mib_id):
        raise HTTPException(status_code=404, detail="MIB not found")
    snmp_mibs.clear_cache()
    await _audit(
        "monitoring",
        "snmp_mib.deleted",
        user=_session_user(request),
        detail=f"id={mib_id}",
        correlation_id=_corr_id(request),
    )
    return {"status": "deleted"}


@oid_profiles_router.get("/api/monitoring/hosts/{host_id}/custom-values")
@scoped("host")
async def host_custom_values(host_id: int, request: Request):
    """The latest value of each custom OID (and table row) read from a host,
    text values too."""
    await require_host(request, host_id)
    return {"host_id": host_id, "values": await db.get_custom_oid_values(host_id)}
