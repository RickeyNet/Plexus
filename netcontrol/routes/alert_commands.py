"""Run what to check: an alert's show commands, run from its page or when it
is raised, the output kept with the alert
(``/api/monitoring/alerts/{id}/commands``; docs/monitoring.md, "Run the show
commands of an alert").

Which commands: ``netcontrol.alert_commands`` (per catalog entry and device
type). Sending, storing, masking and reading them is the command runner's
(``netcontrol/routes/command_runs.py``): the same allow list, checked again
right before the device is sent anything, and ``command_runs`` rows that
carry ``alert_id``. They go with the alert, not with the job history.

Gated where the router is mounted: ``monitoring`` and ``jobs``, and
``jobs.write`` to run. A caller who cannot read the alert gets its 404; a
run needs write access to the device.

At raise time (``on_alert_raised``, the hook of every new alert; off unless
``alert_commands_on_raise``) Plexus signs in as unattended collection does,
with the service credential, to a confirmed address only. A burst of alerts
must not become a burst of sessions: ``RAISED_AT_ONCE`` devices at a time,
``RAISED_WAITING`` waiting at most, and ``RAISED_PER_HOST`` runs per device
in ``RAISED_WINDOW_SECONDS``; what is over is not run (logged), and can be
run from the alert page. The limits are per server process.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from netcontrol import alert_commands
from netcontrol.managed_targets import unattended_credential
from netcontrol.object_scope import group_filter, require_object_host, scoped
from netcontrol.routes import command_runs, state
from netcontrol.routes.monitoring import _ALERT_NOT_FOUND, _require_alert_row
from netcontrol.routes.shared import _audit, _corr_id, device_login
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging, increment_metric

LOGGER = configure_logging("plexus.alert_commands")

router = APIRouter(prefix="/api/monitoring/alerts")

RAISED_AT_ONCE = 4
RAISED_WAITING = 50
RAISED_PER_HOST = 3
RAISED_WINDOW_SECONDS = 600

NO_DEVICE = "This alert is not about an inventory device"
NO_COMMAND = "No show command helps with this alert on this device type"
NO_SERVICE_CREDENTIAL = "No service credential is set, so Plexus could not sign in when the alert was raised"

_raised_gate = asyncio.Semaphore(RAISED_AT_ONCE)
_raised_tasks: set[asyncio.Future[Any]] = set()
_raised_starts: dict[int, deque[float]] = {}


class AlertCommandsRun(BaseModel):
    """``credential_id``: what to sign in with (none: the default credential)."""

    credential_id: int | None = None


async def _alert_and_host(request: Request, alert_id: int) -> tuple[dict, dict | None]:
    """The alert and its device (None: it has none), or the alert's 404."""
    alert = await db.get_monitoring_alert(alert_id)
    if not alert:
        raise HTTPException(404, _ALERT_NOT_FOUND)
    await _require_alert_row(request, alert)
    host_id = alert.get("host_id")
    return alert, await db.get_host(int(host_id)) if host_id is not None else None


@router.get("/{alert_id}/commands")
@scoped("alert")
async def get_alert_commands(alert_id: int, request: Request) -> dict:
    """``commands``: what a run would send now (``reason``: why none), and
    ``runs``: those made for this alert, newest first. The output of one is
    ``GET /api/command-runs/{id}/hosts/{run_host_id}``."""
    alert, host = await _alert_and_host(request, alert_id)
    commands = alert_commands.commands_for(alert, host.get("device_type")) if host else []
    return {
        "commands": commands,
        "reason": "" if commands else (NO_COMMAND if host else NO_DEVICE),
        "runs": await db.list_alert_command_runs(alert_id, group_ids=(await group_filter(request)).get("group_ids")),
    }


@router.post("/{alert_id}/commands", status_code=202)
@scoped("alert")
async def run_alert_commands(alert_id: int, request: Request, body: AlertCommandsRun | None = None) -> dict:
    """Run the alert's show commands on its device and keep the output with
    the alert; answers the run's id, the run goes on."""
    alert, host = await _alert_and_host(request, alert_id)
    if host is None:
        raise HTTPException(400, NO_DEVICE)
    await require_object_host(request, int(host["id"]), write=True, not_found=_ALERT_NOT_FOUND)
    commands = alert_commands.commands_for(alert, host.get("device_type"))
    if not commands:
        raise HTTPException(400, NO_COMMAND)
    credential, deferred = await command_runs.sign_in(request, body.credential_id if body else None)
    refusal = command_runs.skip_reason(host, commands, credential, deferred=deferred)
    if refusal:
        raise HTTPException(400, refusal)
    if any(run["status"] in ("queued", "running") for run in await db.list_alert_command_runs(alert_id)):
        raise HTTPException(409, "The show commands of this alert are already running")
    await command_runs.require_run_slot()
    user = command_runs.caller_name(request)
    run_id, run_host_id = await _store(alert_id, host, commands, user)
    await _audit(
        "jobs",
        "command_run.start",
        user=user,
        detail=f"id={run_id} alert_id={alert_id} host_id={host['id']} commands={'; '.join(commands)}",
        correlation_id=_corr_id(request),
    )
    command_runs.launch(run_id, [(run_host_id, host, commands, [])], credential)
    return {"id": run_id, "status": "running"}


async def _store(alert_id: int, host: dict, commands: list[str], user: str, skip: str = "") -> tuple[int, int]:
    run_id, hosts = await db.create_command_run(
        name=f"Alert {alert_id}",
        group_id=None,
        sets=[],
        commands=commands,
        created_by=user,
        hosts=[{**host, "skip": skip}],
        alert_id=alert_id,
    )
    return run_id, hosts[int(host["id"])]


# ── When the alert is raised ─────────────────────────────────────────────────


def _wanted(alert: dict) -> bool:
    config, rank = state.MONITORING_CONFIG, state.ALERT_SEVERITY_RANK
    if not config.get("alert_commands_on_raise") or alert.get("host_id") is None:
        return False
    least = str(config.get("alert_commands_min_severity") or state.MONITORING_DEFAULTS["alert_commands_min_severity"])
    return rank.get(str(alert.get("severity") or ""), 1) >= rank.get(least, 2)


def within_limits(
    host_id: int, now: float, waiting: set[asyncio.Future[Any]], started: dict[int, deque[float]]
) -> bool:
    """Whether one more run may start for this device; counts it in
    ``started`` when so. ``waiting``: the runs under way or waiting. What runs
    when an alert is raised holds to these limits, each kind its own count."""
    if len(waiting) >= RAISED_WAITING:
        return False
    for known in [h for h, starts in started.items() if now - starts[-1] >= RAISED_WINDOW_SECONDS]:
        del started[known]
    starts = started.setdefault(host_id, deque(maxlen=RAISED_PER_HOST))
    if len(starts) == RAISED_PER_HOST and now - starts[0] < RAISED_WINDOW_SECONDS:
        return False
    starts.append(now)
    return True


def _within_limits(host_id: int, now: float) -> bool:
    return within_limits(host_id, now, _raised_tasks, _raised_starts)


async def raised_sign_in(host: dict, commands: list[str]) -> tuple[dict | None, str]:
    """The sign-in of a run made when an alert is raised: the service
    credential, or why the device is not signed in to."""
    credential = await unattended_credential()
    if credential is None:
        return None, NO_SERVICE_CREDENTIAL
    skip = command_runs.skip_reason(host, commands, credential, deferred=True)
    if not skip:
        try:
            device_login(credential)
        except RuntimeError as exc:
            # Written for the user by routes.crypto; holds no secret.
            skip = f"Credential check failed: {exc}"
    return credential, skip


async def on_alert_raised(alert: dict) -> None:
    """The hook of every new alert (``db.set_alert_raised_hook``): start its
    show commands when the settings ask for it. Returns at once."""
    if not _wanted(alert) or not alert_commands.topics_of(alert):
        return
    if not _within_limits(int(alert["host_id"]), time.monotonic()):
        LOGGER.warning("alert %s: show commands not run, too many alerts at once", alert["alert_id"])
        increment_metric("alert_commands.over_limit")
        return
    supervise_task(
        asyncio.ensure_future(collect_for_alert(alert)), f"alert {alert['alert_id']} commands", group=_raised_tasks
    )


async def collect_for_alert(alert: dict) -> int | None:
    """Run a new alert's show commands with the service credential. A device
    Plexus may not or cannot sign in to keeps a run that says why. Returns
    the run's id, None when there is nothing to run."""
    async with _raised_gate:
        host = await db.get_host(int(alert["host_id"]))
        commands = alert_commands.commands_for(alert, host.get("device_type")) if host else []
        if host is None or not commands:
            return None
        credential, skip = await raised_sign_in(host, commands)
        alert_id = int(alert["alert_id"])
        run_id, run_host_id = await _store(alert_id, host, commands, "", skip)
        if skip or credential is None:
            await db.finish_command_run(run_id)
            return run_id
        await _audit(
            "jobs",
            "command_run.start",
            user="",
            detail=f"id={run_id} alert_id={alert_id} host_id={host['id']} raised=1 commands={'; '.join(commands)}",
        )
        await command_runs.launch(run_id, [(run_host_id, host, commands, [])], credential)
        return run_id
