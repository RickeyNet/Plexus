"""Diagnosis runbooks, the read-only step lists, and their runs (``/api/diagnosis``;
docs/superpowers/specs/2026-12-24-diagnosis-runbooks-design.md).

- ``GET /api/diagnosis/runbooks?device_type=``: the runbooks, or those of one
  device type.
- ``GET /api/diagnosis/runbooks/{id}``: one with its steps.
- ``POST /api/diagnosis/runbooks``: a new custom runbook.
- ``PUT /api/diagnosis/runbooks/{id}``: save a new version of one.
- ``PUT /api/diagnosis/runbooks/{id}/on-alerts``: set only the alerts that
  start one, a built-in included.
- ``DELETE /api/diagnosis/runbooks/{id}``: delete one (its creator or an admin).
- ``POST /api/diagnosis/runs``: run one on a device, or join the run of it
  already going on there.
- ``GET /api/diagnosis/runs?host_id=&alert_id=`` and ``/runs/{id}``.
- ``POST /api/diagnosis/runs/{id}/cancel``: its starter or an admin.

Feature ``jobs`` (changing and running: ``jobs.write``), gated where the router is
mounted. Built-in runbooks cannot be changed or deleted, apart from the alerts
that start them. Runbooks are shared
definitions that name no device, so object scope does not apply. A run is
about a device: it needs write access to start one there and read access to
see it, else it is an unknown run.

A runbook may name the alerts that start it (``on_alerts``: an alert's metric,
its type or its alert rule's name, as a running check does). When
``diagnosis_on_alert_raise`` is on (off unless an admin turns it on) a new
alert of an inventory device starts them (``on_alert_raised``, the hook of
every new alert), with the credential rules and limits of the alert's show
commands (``netcontrol/routes/alert_commands.py``). A run that is not made is
stored as ``skipped`` and says why. A repeat of an open alert is not a new one.

A run (``netcontrol/diagnosis_runner.py``) goes on after the answer. It holds
no device output: a step names the command run that does (``GET
/api/command-runs/{command_run_id}/hosts/{command_run_host_id}``, masked for
the reader) or the path test run (``GET
/api/monitoring/path-tests/{path_test_id}/runs/{path_run_id}``, scoped).

What a step may be is checked by ``netcontrol/diagnosis_runbooks.py``; a step
that is not read-only or not on an allow list is refused with the reason.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections import deque
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from netcontrol import diagnosis_runner, running_checks as rc
from netcontrol.diagnosis_runbooks import RunbookError, clean_on_alerts, clean_runbook
from netcontrol.object_scope import group_filter, require_host, require_row, scope_exempt, scoped
from netcontrol.routes import alert_commands, command_runs, path_tests, running_checks, state
from netcontrol.routes.monitoring import _ALERT_NOT_FOUND, _require_alert_row
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    request_session,
    require_any_feature,
    require_owner_or_admin,
)
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging, increment_metric

LOGGER = configure_logging("plexus.diagnosis")

router = APIRouter(prefix="/api/diagnosis")

RUNBOOK_NOT_FOUND = "Runbook not found"
BUILT_IN = "Built-in runbooks cannot be changed or deleted, apart from the alerts that start them"
CHANGED = "This runbook was changed by someone else; open it again before saving"
RUN_NOT_FOUND = "Diagnosis run not found"
RUN_ENDED = "This run has already ended"
OTHER_DEVICE = "This alert is not about this device"
WRONG_TYPE = "This runbook is not for this device type"
PATH_TEST_NEEDED = "Choose the path test to check"
PATH_TEST_UNUSED = "This runbook does not check a path test"
OTHER_PATH_TEST = "This runbook is already running on this device for another path test"
CANCELLED = "The run was cancelled before it finished."
_MAX_ID, _MAX_BIG_ID = 2**31 - 1, 2**63 - 1
_SHARED = "runbooks are shared definitions that name no device"

SUPPRESSED = "Not run: alerts of this device are suppressed."
OVER_LIMIT = "Not run: too many alerts at once. Run it from here if the problem is still there."
ALREADY_RUNNING = "Not run: this runbook was already running on this device."
NO_ALERT_PATH_TEST = "Not run: this runbook checks a path test, and this alert is not about one."
STOPPING = "Not run: Plexus was stopping. Run it from here if the problem is still there."

_raised_gate = asyncio.Semaphore(alert_commands.RAISED_AT_ONCE)
_raised_tasks: set[asyncio.Future[Any]] = set()
# The alert and runbook of each task above, for ``stop``.
_raised_for: weakref.WeakKeyDictionary[asyncio.Future[Any], tuple[dict, int]] = weakref.WeakKeyDictionary()
_raised_starts: dict[int, deque[float]] = {}


class RunbookBody(BaseModel):
    """A runbook as sent; ``clean_runbook`` checks what is in it."""

    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=1000)
    device_types: list[str] = Field(max_length=100)
    findings: dict[str, str] = Field(default_factory=dict, max_length=100)
    default_finding: str = Field(default="", max_length=100)
    # None on a save: those stored stay.
    on_alerts: list[str] | None = Field(default=None, max_length=100)
    steps: list[dict[str, Any]] = Field(max_length=100)


class RunbookUpdate(RunbookBody):
    """``version``: the one that was edited; refused (409) if saved since."""

    version: int | None = Field(default=None, ge=1, le=2**31 - 1)


class RunbookAlerts(BaseModel):
    """``version``: as in ``RunbookUpdate``."""

    on_alerts: list[str] = Field(max_length=100)
    version: int | None = Field(default=None, ge=1, le=2**31 - 1)


def _checked(body: RunbookBody) -> dict:
    try:
        return clean_runbook(body.model_dump(exclude={"version"}))
    except RunbookError as exc:
        raise HTTPException(400, exc.reason) from exc


async def _runbook(runbook_id: int) -> dict:
    # An id past the column's range is an unknown id, not a database error.
    runbook = await db.get_diagnosis_runbook(runbook_id) if 0 < runbook_id < 2**31 else None
    if runbook is None:
        raise HTTPException(404, RUNBOOK_NOT_FOUND)
    return runbook


async def _custom_runbook(runbook_id: int) -> dict:
    runbook = await _runbook(runbook_id)
    if runbook["built_in"]:
        raise HTTPException(403, BUILT_IN)
    return runbook


async def _record(request: Request, action: str, runbook_id: int, version: int, name: str) -> None:
    await _audit(
        "jobs",
        f"diagnosis_runbook.{action}",
        user=(request_session(request) or {}).get("user", ""),
        detail=f"id={runbook_id} version={version} name={name}",
        correlation_id=_corr_id(request),
    )


@router.get("/runbooks")
@scope_exempt(_SHARED)
async def list_runbooks(device_type: str = Query(default="", max_length=64)) -> dict:
    runbooks = await db.list_diagnosis_runbooks()
    if device_type:
        runbooks = [r for r in runbooks if device_type in r["device_types"]]
    return {"runbooks": runbooks}


@router.get("/runbooks/{runbook_id}")
@scope_exempt(_SHARED)
async def get_runbook(runbook_id: int) -> dict:
    return await _runbook(runbook_id)


@router.post("/runbooks", status_code=201)
@scope_exempt(_SHARED)
async def create_runbook(body: RunbookBody, request: Request) -> dict:
    runbook = _checked(body)
    user = (request_session(request) or {}).get("user", "")
    runbook_id = await db.create_diagnosis_runbook(runbook, created_by=user)
    await _record(request, "create", runbook_id, 1, runbook["name"])
    return await _runbook(runbook_id)


@router.put("/runbooks/{runbook_id}")
@scope_exempt(_SHARED)
async def update_runbook(runbook_id: int, body: RunbookUpdate, request: Request) -> dict:
    stored = await _custom_runbook(runbook_id)
    if body.on_alerts is None:
        body.on_alerts = stored["on_alerts"]
    runbook = _checked(body)
    if not await db.update_diagnosis_runbook(runbook_id, runbook, version=body.version):
        await _runbook(runbook_id)  # deleted meanwhile: 404
        raise HTTPException(409, CHANGED)
    saved = await _runbook(runbook_id)
    await _record(request, "update", runbook_id, saved["version"], saved["name"])
    return saved


@router.put("/runbooks/{runbook_id}/on-alerts")
@scope_exempt(_SHARED)
async def set_runbook_alerts(runbook_id: int, body: RunbookAlerts, request: Request) -> dict:
    await _runbook(runbook_id)
    try:
        names = clean_on_alerts(body.on_alerts)
    except RunbookError as exc:
        raise HTTPException(400, exc.reason) from exc
    if not await db.set_diagnosis_runbook_alerts(runbook_id, names, version=body.version):
        await _runbook(runbook_id)  # deleted meanwhile: 404
        raise HTTPException(409, CHANGED)
    saved = await _runbook(runbook_id)
    await _record(request, "set_alerts", runbook_id, saved["version"], saved["name"])
    return saved


@router.delete("/runbooks/{runbook_id}")
@scope_exempt(_SHARED)
async def delete_runbook(runbook_id: int, request: Request) -> dict:
    runbook = await _custom_runbook(runbook_id)
    await require_owner_or_admin(request, runbook["created_by"])
    if not await db.delete_diagnosis_runbook(runbook_id):
        raise HTTPException(404, RUNBOOK_NOT_FOUND)
    await _record(request, "delete", runbook_id, runbook["version"], runbook["name"])
    return {"ok": True}


# ── Runs ─────────────────────────────────────────────────────────────────────


class RunCreate(BaseModel):
    """``path_test_id``: needed by a runbook with a path step, refused by any
    other. ``credential_id``: what to sign in with (none: the default one)."""

    runbook_id: int = Field(ge=1, le=_MAX_ID)
    host_id: int = Field(ge=1, le=_MAX_ID)
    alert_id: int | None = Field(default=None, ge=1, le=_MAX_BIG_ID)
    path_test_id: int | None = Field(default=None, ge=1, le=_MAX_ID)
    credential_id: int | None = Field(default=None, ge=1, le=_MAX_ID)


async def _run(request: Request, run_id: int) -> dict:
    """The run when the caller may read its device, else 404."""
    known = 0 < run_id <= _MAX_ID
    run = await db.get_diagnosis_run(run_id, **await group_filter(request)) if known else None
    if run is None:
        raise HTTPException(404, RUN_NOT_FOUND)
    return run


async def _require_subject(request: Request, body: RunCreate, runbook: dict) -> None:
    """The alert and the path test named must be the caller's to read, and
    fit the device and the runbook."""
    if body.alert_id is not None or body.path_test_id is not None:
        await require_any_feature(request, "monitoring")
    if body.alert_id is not None:
        alert = await db.get_monitoring_alert(body.alert_id)
        if not alert:
            raise HTTPException(404, _ALERT_NOT_FOUND)
        await _require_alert_row(request, alert)
        if alert.get("host_id") != body.host_id:
            raise HTTPException(400, OTHER_DEVICE)
    if diagnosis_runner.reads_path(runbook) != (body.path_test_id is not None):
        raise HTTPException(400, PATH_TEST_NEEDED if body.path_test_id is None else PATH_TEST_UNUSED)
    if body.path_test_id is not None:
        test = await db.get_path_test(body.path_test_id)
        await require_row(request, path_tests.SCOPE_MODEL, test, not_found=path_tests.NOT_FOUND)


async def _joined(request: Request, body: RunCreate) -> dict | None:
    """The run of this runbook going on on this device, if any."""
    run_id = await db.get_running_diagnosis_run_id(body.runbook_id, body.host_id)
    if run_id is None:
        return None
    run = await _run(request, run_id)
    if run["path_test_id"] != body.path_test_id:
        raise HTTPException(409, OTHER_PATH_TEST)
    return {**run, "joined": True}


@router.post("/runs", status_code=202)
@scoped("host")
async def start_run(body: RunCreate, request: Request) -> dict:
    """Start a run and answer it as it stands; it goes on after the answer.
    ``joined``: it was already going on, started by ``started_by``."""
    host = await require_host(request, body.host_id, write=True)
    runbook = await _runbook(body.runbook_id)
    if host.get("device_type") not in runbook["device_types"]:
        raise HTTPException(400, WRONG_TYPE)
    await _require_subject(request, body, runbook)
    if joined := await _joined(request, body):
        return joined

    credential, deferred = None, False
    if diagnosis_runner.signs_in(runbook):
        credential, deferred = await command_runs.sign_in(request, body.credential_id)
    user = command_runs.caller_name(request)
    # Someone else may start it, and even see it end, in the same moment.
    for _attempt in range(3):
        run_id = await db.create_diagnosis_run(
            runbook,
            host,
            started_by=user,
            started_by_id=(request_session(request) or {}).get("user_id"),
            alert_id=body.alert_id,
            path_test_id=body.path_test_id,
            server=diagnosis_runner.server_name(),
        )
        if run_id is not None:
            break
        if joined := await _joined(request, body):
            return joined
    else:
        raise HTTPException(409, "This runbook is being run on this device; try again")
    diagnosis_runner.launch(
        diagnosis_runner.DiagnosisRun(
            id=run_id,
            runbook=runbook,
            host=host,
            user=user,
            credential=credential,
            deferred=deferred,
            alert_id=body.alert_id,
            path_test_id=body.path_test_id,
        )
    )
    await _audit(
        "jobs",
        "diagnosis_run.start",
        user=user,
        detail=f"id={run_id} runbook_id={runbook['id']} version={runbook['version']} host_id={host['id']}",
        correlation_id=_corr_id(request),
    )
    return {**await _run(request, run_id), "joined": False}


@router.get("/runs")
@scoped("list")
async def list_runs(
    request: Request,
    host_id: int | None = Query(default=None, ge=1, le=_MAX_ID),
    alert_id: int | None = Query(default=None, ge=1, le=_MAX_BIG_ID),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=_MAX_ID),
) -> dict:
    """The runs on the devices the caller may read, newest first, no steps."""
    readable = await command_runs.readable_groups(request)
    runs = await db.list_diagnosis_runs(
        host_id=host_id, alert_id=alert_id, group_ids=readable, limit=limit, offset=offset
    )
    return {"runs": runs}


@router.get("/runs/{run_id}")
@scoped("run")
async def get_run(run_id: int, request: Request) -> dict:
    """A run with each step's ``result`` (empty: not ended yet)."""
    run = await _run(request, run_id)
    if run["status"] == "finished":
        from netcontrol.routes.fix_rules import pending_fixes

        if fixes := await pending_fixes(request, run_id=run_id):
            run["fix_proposal"] = fixes[0]
    return run


@router.post("/runs/{run_id}/cancel")
@scoped("run")
async def cancel_run(run_id: int, request: Request) -> dict:
    """End a run before its next step. A command already sent finishes, and
    its output stays in its command run."""
    run = await _run(request, run_id)
    await require_owner_or_admin(request, run["started_by"])
    if not await db.finish_diagnosis_run(run_id, "cancelled", "cancelled", CANCELLED):
        raise HTTPException(409, RUN_ENDED)
    await _audit(
        "jobs",
        "diagnosis_run.cancel",
        user=command_runs.caller_name(request),
        detail=f"id={run_id}",
        correlation_id=_corr_id(request),
    )
    return await _run(request, run_id)


# ── When an alert is raised ──────────────────────────────────────────────────


async def _skip(runbook: dict, host: dict, alert: dict, reason: str) -> int | None:
    """Keep the reason only on the occurrence that requested this run."""
    return await db.create_diagnosis_run(
        runbook,
        host,
        started_by="",
        alert_id=int(alert["alert_id"]),
        expected_generation=alert["fix_generation"],
        skip=reason,
    )


async def on_alert_raised(alert: dict) -> None:
    """The hook of every new alert (``db.set_alert_raised_hook``): start the
    runbooks that name it, on its device. Returns without waiting for them."""
    if not state.MONITORING_CONFIG.get("diagnosis_on_alert_raise") or alert.get("host_id") is None:
        return
    if not alert.get("fix_generation"):
        return
    runbooks = [r for r in await db.list_diagnosis_runbooks() if r["on_alerts"]]
    if not runbooks:
        return
    names = await running_checks.alert_names(alert)
    host = await db.get_host(int(alert["host_id"]))
    if host is None:
        return
    host_id = int(host["id"])
    wanted = [r for r in runbooks if host.get("device_type") in r["device_types"] and rc.runs_on(r, names)]
    if not wanted:
        return
    suppressed = await db.is_alert_suppressed(host_id, str(alert.get("metric") or ""), host.get("group_id"))
    for runbook in wanted:
        path_test_id = None
        if diagnosis_runner.reads_path(runbook) and alert.get("subject_kind") == "path_test":
            ref = str(alert.get("subject_ref") or "")
            path_test_id = int(ref) if ref.isdecimal() else None
        if suppressed:
            await _skip(runbook, host, alert, SUPPRESSED)
        elif diagnosis_runner.reads_path(runbook) and path_test_id is None:
            await _skip(runbook, host, alert, NO_ALERT_PATH_TEST)
        elif not alert_commands.within_limits(host_id, time.monotonic(), _raised_tasks, _raised_starts):
            LOGGER.warning("alert %s: diagnosis not run, too many alerts at once", alert["alert_id"])
            increment_metric("diagnosis.over_limit")
            await _skip(runbook, host, alert, OVER_LIMIT)
        else:
            task = supervise_task(
                asyncio.ensure_future(run_for_alert(alert, int(runbook["id"]), path_test_id)),
                f"alert {alert['alert_id']} diagnosis {runbook['id']}",
                group=_raised_tasks,
            )
            _raised_for[task] = (alert, int(runbook["id"]))


async def run_for_alert(alert: dict, runbook_id: int, path_test_id: int | None = None) -> int | None:
    """Run one runbook for a new alert, when its turn comes. Returns the run's
    id, None when the runbook, device or triggering occurrence is gone by then."""
    async with _raised_gate:
        runbook = await db.get_diagnosis_runbook(runbook_id)
        host = await db.get_host(int(alert["host_id"]))
        if runbook is None or host is None or host.get("device_type") not in runbook["device_types"]:
            return None
        credential = None
        if diagnosis_runner.signs_in(runbook):
            credential, refusal = await alert_commands.raised_sign_in(host, ["-"])
            if refusal:
                return await _skip(runbook, host, alert, f"Not run: {refusal}")
        alert_id = int(alert["alert_id"])
        run_id = await db.create_diagnosis_run(
            runbook,
            host,
            started_by="",
            alert_id=alert_id,
            expected_generation=alert["fix_generation"],
            path_test_id=path_test_id,
            server=diagnosis_runner.server_name(),
        )
        if run_id is None:
            # An ended occurrence also returns None; the same guard on the
            # skipped row prevents attaching a reason to a later occurrence.
            return await _skip(runbook, host, alert, ALREADY_RUNNING)
        await _audit(
            "jobs",
            "diagnosis_run.start",
            user="",
            detail=f"id={run_id} runbook_id={runbook_id} version={runbook['version']} "
            f"host_id={host['id']} alert_id={alert_id} raised=1",
        )
        await diagnosis_runner.launch(
            diagnosis_runner.DiagnosisRun(
                id=run_id,
                runbook=runbook,
                host=host,
                user="",
                credential=credential,
                deferred=True,
                alert_id=alert_id,
                path_test_id=path_test_id,
            )
        )
        return run_id


async def _skip_stopped(alert: dict, runbook_id: int) -> None:
    """Say on the alert that a run cancelled by ``stop`` was not made, unless
    it had been made by then."""
    alert_id = int(alert["alert_id"])
    made = await db.list_diagnosis_runs(alert_id=alert_id)
    if any(r["runbook_id"] == runbook_id and not r["started_by"] for r in made):
        return
    runbook = await db.get_diagnosis_runbook(runbook_id)
    host = await db.get_host(int(alert["host_id"]))
    if runbook is not None and host is not None and host.get("device_type") in runbook["device_types"]:
        await _skip(runbook, host, alert, STOPPING)


async def stop() -> None:
    """At shutdown: cancel the runs waiting for their turn, so none starts now,
    keep on their alerts why, and end those going on as interrupted."""
    waiting = {task: _raised_for.get(task) for task in _raised_tasks}
    for task in waiting:
        task.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)
    for task, queued in waiting.items():
        if queued is None or not task.cancelled():
            continue
        try:
            await _skip_stopped(*queued)
        except Exception as exc:  # the rest of shutdown must still happen
            LOGGER.warning("alert %s: diagnosis skip not stored: %s", queued[0]["alert_id"], type(exc).__name__)
    await diagnosis_runner.stop()
