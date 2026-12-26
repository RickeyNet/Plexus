"""
saved_paths.py -- Saved paths: path traces kept under a name, run on a
schedule, with an alert when the verdict or the hops change, runs as of a
past date, and two runs compared (docs/path-trace.md, "Saved paths").

Reads follow the ``topology`` feature, changes and runs ``topology.write``.
A run reads stored data only and sends nothing to the network. It traces over
the whole map, so saved paths are for callers who see the whole map: one
limited to selected inventory groups gets an empty list, 404 for any id and
403 on a create.

The first run is what the path is expected to be. A later run that differs
from it in verdict or hops (``trace_compare.differs``) makes the path
``changed`` and raises one alert (``subject_kind`` ``saved_path``, no host);
a run that is as expected again, or accepting the new path, resolves it. Only
a path on a schedule alerts. A run as of a past date is stored to be read and
compared, and changes nothing else.

The scheduler (``saved_path_loop``) claims the due paths in the database (so
two servers never run the same one) and traces them all with one ``Tracer``:
gathering the map is the expensive part. It rests while monitoring is off.
"""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator

import netcontrol.routes.state as state
from netcontrol import trace_compare
from netcontrol.integrations.pathtrace.apps import MAX_LENGTH as MAX_APP_LENGTH
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.source_user import clean_source_user
from netcontrol.object_scope import refuse_scoped, request_scope, scoped
from netcontrol.routes.meraki_topology import _path_tracer, trace_flow
from netcontrol.routes.past_paths import parse_as_of, past_tracer
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.saved_paths")

NOT_FOUND = "Saved path not found"
RUN_NOT_FOUND = "Saved path run not found"
MAX_SAVED_PATHS = 200
MAX_RUNS_RETURNED = 200
MIN_INTERVAL, MAX_INTERVAL = 300, 604_800
TICK_SECONDS = 30.0
# Paths traced in one pass, all with one tracer.
BATCH = 25
# A claim older than this died with its process: taken over.
CLAIM_STALE_SECONDS = 900
ALERT_TYPE = METRIC = "saved_path"
_STOPPED = ("blocked", "unreachable")
_RUN_ERROR = "The trace could not be run. The server log has the details."


# ── Payloads ─────────────────────────────────────────────────────────────────


class _Settings(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scheduled: bool = True
    interval_seconds: int = Field(default=3600, ge=MIN_INTERVAL, le=MAX_INTERVAL)
    alert_on_change: bool = True

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name is required")
        return " ".join(value.split())


class SavedPathCreate(_Settings):
    """The query of ``GET /api/topology/path`` with a name and a schedule."""

    source: str = Field(min_length=1, max_length=253)
    destination: str = Field(default="", max_length=253)
    source_node: str = Field(default="", max_length=300)
    destination_node: str = Field(default="", max_length=300)
    destination_app: str = Field(default="", max_length=MAX_APP_LENGTH)
    protocol: Literal["", "tcp", "udp", "icmp"] = ""
    port: int | None = Field(default=None, ge=0, le=65535)
    source_user: str = Field(default="", max_length=256)


class SavedPathUpdate(_Settings):
    """What can change: the trace itself cannot, its runs answer it."""


class SavedPathRun(BaseModel):
    as_of: str | None = Field(default=None, max_length=40)


_PUBLIC = (
    "id",
    "name",
    "source",
    "source_node",
    "destination",
    "destination_node",
    "destination_app",
    "protocol",
    "port",
    "source_user",
    "scheduled",
    "interval_seconds",
    "alert_on_change",
    "status",
    "verdict",
    "summary",
    "last_run_at",
    "last_changed_at",
    "last_error",
    "last_run_id",
    "expected_run_id",
    "created_by",
    "created_at",
    "updated_at",
)


def _payload(row: dict) -> dict:
    """The saved path of the API. ``status``: ``unknown`` (not run yet),
    ``expected``, ``changed`` or ``error``."""
    return {key: row.get(key) for key in _PUBLIC}


def _dedup_key(path_id: int) -> str:
    return f"savedpath:{path_id}"


def _crosses(result: dict[str, Any], host_id: int) -> bool:
    """Whether a run's hops, either way or on an equal-cost path, include the
    inventory host (its id is its node on the map)."""
    for name in ("request", "reply"):
        direction = result.get(name) or {}
        for path in (direction, *(direction.get("paths") or [])):
            if any(hop.get("node") == host_id for hop in path.get("hops") or []):
                return True
    return False


# ── Running ──────────────────────────────────────────────────────────────────


async def _trace(tracer: Tracer, path: dict) -> dict[str, Any]:
    result, _address = await trace_flow(
        tracer,
        path["source"],
        path["destination"] or None,
        source_node=path["source_node"] or None,
        destination_node=path["destination_node"] or None,
        protocol=path["protocol"],
        port=path["port"],
        destination_app=path["destination_app"] or None,
        source_user=path["source_user"],
    )
    return result


def _stored(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "verdict": trace_compare.verdict_of(result),
        "summary": str(result.get("summary") or ""),
        "fingerprint": trace_compare.fingerprint(result),
        "result": result,
    }


async def _resolve(path_id: int) -> None:
    await db.resolve_monitoring_alerts(_dedup_key(path_id))
    await db.set_saved_path_alerted(path_id, False)


def _flow_text(path: dict) -> str:
    traffic = path["protocol"] + (f"/{path['port']}" if path["protocol"] and path["port"] is not None else "")
    ends = f"{path['source']} to {path['destination_app'] or path['destination']}"
    return f"{ends}, {traffic or 'any traffic'}"


async def _apply_alert(path: dict, outcome: dict, result: dict[str, Any]) -> None:
    """Raise, renew or resolve the path's alert after a run. One that a
    suppression holds back, or that fails, is raised by a later run."""
    if not (outcome["scheduled"] and outcome["alert_on_change"]):
        return
    path_id = int(path["id"])
    if not outcome["unexpected"]:
        if outcome["alerted"]:
            await _resolve(path_id)
        return
    if outcome["alerted"] and not outcome["changed"]:
        return
    raised = False
    try:
        if not await alert_suppressed(None, METRIC):
            stopped = (
                trace_compare.verdict_of(result) in _STOPPED
                and trace_compare.verdict_of(outcome["expected"]) not in _STOPPED
            )
            await deliver_alert(
                host_id=None,
                name=path["name"],
                alert_type=ALERT_TYPE,
                metric=METRIC,
                message=f"Saved path {path['name']} ({_flow_text(path)}) changed. "
                + trace_compare.change_text(outcome["expected"], result),
                severity="critical" if stopped else "warning",
                dedup_key=_dedup_key(path_id),
                subject_kind="saved_path",
                subject_ref=str(path_id),
                subject_name=path["name"],
                escalate=True,
            )
            raised = True
    finally:
        if raised != outcome["alerted"]:
            await db.set_saved_path_alerted(path_id, raised)


async def _record(path: dict, started: datetime, result: dict[str, Any]) -> int | None:
    """Store a run over today's data and act on it; the run's id, ``None``
    when the path was deleted meanwhile."""
    outcome = await db.record_saved_path_run(
        int(path["id"]), started_at=started, run=_stored(result), differs=trace_compare.differs
    )
    if outcome is None:
        return None
    try:
        await _apply_alert(path, outcome, result)
    except Exception as exc:  # noqa: BLE001 - the run is stored either way
        LOGGER.warning("saved paths: the alert of path %s failed: %s", path["id"], type(exc).__name__)
    return int(outcome["run_id"])


async def run_due_saved_paths(now: datetime | None = None) -> int:
    """Run the due paths, up to ``BATCH``; returns how many were claimed."""
    started = now or datetime.now(UTC)
    due = await db.claim_due_saved_paths(started, CLAIM_STALE_SECONDS, BATCH)
    if not due:
        return 0
    try:
        tracer = await asyncio.to_thread(await _path_tracer())
    except Exception as exc:  # noqa: BLE001 - said on each path, tried again at its interval
        LOGGER.warning("saved paths: the map could not be read: %s", type(exc).__name__)
        for path in due:
            await db.fail_saved_path_run(int(path["id"]), started, _RUN_ERROR)
        return len(due)
    for path in due:
        try:
            await _record(path, started, await _trace(tracer, path))
        except ValueError as exc:  # the tracer's own words on the ends
            await db.fail_saved_path_run(int(path["id"]), started, str(exc))
        except Exception as exc:  # noqa: BLE001 - one path never stops the others
            LOGGER.warning("saved paths: path %s failed: %s", path["id"], type(exc).__name__)
            await db.fail_saved_path_run(int(path["id"]), started, _RUN_ERROR)
    return len(due)


async def saved_path_loop() -> None:
    """The saved path scheduler: every ``TICK_SECONDS``, run the due paths
    while monitoring is enabled."""
    while True:
        await asyncio.sleep(TICK_SECONDS + random.uniform(0, 1))
        try:
            if state.MONITORING_CONFIG.get("enabled"):
                await run_due_saved_paths()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop never dies
            LOGGER.warning("saved path loop failed: %s", type(exc).__name__)


# ── Routes ───────────────────────────────────────────────────────────────────


async def _get_or_404(request: Request, path_id: int) -> dict:
    """The saved path; 404 for an unknown id and for a scoped caller."""
    if (await request_scope(request)).restricted:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    path = await db.get_saved_path(path_id)
    if path is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return path


async def _run_or_404(path_id: int, run_id: int) -> dict:
    run = await db.get_saved_path_run(path_id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=RUN_NOT_FOUND)
    return run


async def _check_name(name: str, exclude_id: int | None = None) -> None:
    if await db.saved_path_name_taken(name, exclude_id):
        raise HTTPException(status_code=409, detail=f"A saved path named '{name}' already exists")


async def _log(request: Request, action: str, path: dict, extra: str = "") -> None:
    await _audit(
        "topology",
        f"saved_path.{action}",
        user=_session_user(request),
        detail=f"saved_path_id={path['id']} name='{path['name']}'{extra}",
        correlation_id=_corr_id(request),
    )


@router.get("/api/topology/saved-paths")
@scoped("list")
async def list_saved_paths_api(request: Request, host_id: Annotated[int | None, Query(ge=1)] = None):
    """Every saved path, or with ``host_id`` those whose newest run over
    today's data crosses that inventory host. ``available`` is false for a
    caller limited to selected inventory groups, who has none."""
    if (await request_scope(request)).restricted:
        return {"saved_paths": [], "available": False}
    rows = await db.list_saved_paths()
    if host_id is not None:
        results = await db.list_saved_path_last_results()
        rows = [r for r in rows if _crosses(results.get(int(r["id"]), {}), host_id)]
    return {"saved_paths": [_payload(r) for r in rows], "available": True}


@router.post("/api/topology/saved-paths", status_code=201)
@scoped("create")
async def create_saved_path_api(body: SavedPathCreate, request: Request):
    """Save a trace and run it once: that run is what later ones are
    compared with. A trace that cannot be run is not saved (400)."""
    await refuse_scoped(request)
    fields = body.model_dump()
    if bool(fields["destination"].strip()) == bool(fields["destination_app"].strip()):
        raise HTTPException(status_code=400, detail="One of destination and destination_app is required")
    if await db.count_saved_paths() >= MAX_SAVED_PATHS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_SAVED_PATHS} paths can be saved")
    await _check_name(fields["name"])
    started = datetime.now(UTC)
    tracer = await asyncio.to_thread(await _path_tracer())
    try:
        fields["source_user"] = clean_source_user(fields["source_user"])
        result = await _trace(tracer, fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    path_id = await db.create_saved_path(fields, created_by=_session_user(request))
    path = {**fields, "id": path_id}
    await _record(path, started, result)
    await _log(request, "created", path, f" trace='{_flow_text(path)}'")
    return _payload(await _get_or_404(request, path_id))


@router.put("/api/topology/saved-paths/{path_id}")
@scoped("refused")
async def update_saved_path_api(path_id: int, body: SavedPathUpdate, request: Request):
    path = await _get_or_404(request, path_id)
    await _check_name(body.name, path_id)
    await db.update_saved_path(path_id, body.model_dump())
    if not (body.scheduled and body.alert_on_change):
        await _resolve(path_id)
    await _log(request, "updated", {**path, "name": body.name})
    return _payload(await _get_or_404(request, path_id))


@router.delete("/api/topology/saved-paths/{path_id}")
@scoped("refused")
async def delete_saved_path_api(path_id: int, request: Request):
    path = await _get_or_404(request, path_id)
    await db.resolve_monitoring_alerts(_dedup_key(path_id))
    await db.delete_saved_path(path_id)
    await _log(request, "deleted", path)
    return {"ok": True}


@router.post("/api/topology/saved-paths/{path_id}/run")
@scoped("refused")
async def run_saved_path_api(path_id: int, request: Request, body: SavedPathRun | None = None):
    """Run a path now, or as of a past date (``as_of``). Returns the run's
    id and the path."""
    path = await _get_or_404(request, path_id)
    started = datetime.now(UTC)
    run_id: int | None
    try:
        moment = parse_as_of(body.as_of if body else None)
        if moment is None:
            run_id = await _record(path, started, await _trace(await asyncio.to_thread(await _path_tracer()), path))
        else:
            past = await past_tracer(moment)
            result = past.describe(await _trace(await asyncio.to_thread(past.make_tracer), path))
            run_id = await db.record_past_saved_path_run(path_id, started_at=started, as_of=moment, run=_stored(result))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _log(request, "run", path, f" as_of={moment.isoformat()}" if moment else "")
    return {"run_id": run_id, "saved_path": _payload(await _get_or_404(request, path_id))}


@router.post("/api/topology/saved-paths/{path_id}/accept")
@scoped("refused")
async def accept_saved_path_api(path_id: int, request: Request):
    """Make the newest run what the path is expected to be, and resolve its
    alert."""
    path = await _get_or_404(request, path_id)
    if not await db.accept_saved_path_run(path_id):
        raise HTTPException(status_code=409, detail="The saved path has no run yet")
    await _resolve(path_id)
    await _log(request, "accepted", path)
    return _payload(await _get_or_404(request, path_id))


@router.get("/api/topology/saved-paths/{path_id}/runs")
@scoped("refused")
async def list_saved_path_runs_api(path_id: int, request: Request):
    """The newest runs of a path, without their hops."""
    await _get_or_404(request, path_id)
    return {"saved_path_id": path_id, "runs": await db.list_saved_path_runs(path_id, MAX_RUNS_RETURNED)}


@router.get("/api/topology/saved-paths/{path_id}/runs/{run_id}")
@scoped("refused")
async def get_saved_path_run_api(path_id: int, run_id: int, request: Request):
    """One run with its ``result``, as ``GET /api/topology/path`` gave it."""
    await _get_or_404(request, path_id)
    return await _run_or_404(path_id, run_id)


@router.get("/api/topology/saved-paths/{path_id}/compare")
@scoped("refused")
async def compare_saved_path_runs_api(
    path_id: int, request: Request, before: int = Query(ge=1), after: int = Query(ge=1)
):
    """Two runs of a path side by side (``trace_compare.compare``)."""
    await _get_or_404(request, path_id)
    one, other = await _run_or_404(path_id, before), await _run_or_404(path_id, after)
    comparison = trace_compare.compare(one.pop("result"), other.pop("result"))
    return {"before": one, "after": other, "comparison": comparison}
