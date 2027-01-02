"""Runs a diagnosis runbook on one device, step by step
(docs/superpowers/specs/2026-12-24-diagnosis-runbooks-design.md).

``launch`` starts a stored run (``db.create_diagnosis_run``) in a task of its
own. Each step's result is stored as it ends and picks the next step
(``diagnosis_runbooks.follow``) or the finding. What could not be read is
``not_read``, never a pass or a fail, and never ends the run by itself.

A run always ends: ``finished`` with its finding, ``cancelled``
(``db.finish_diagnosis_run``, seen before the next step), or ``interrupted``
after ``RUN_SECONDS``, on an unexpected error, when Plexus stops (``stop``)
or, when it died, at the next start of Plexus or once its row is stale
(``db.close_stale_diagnosis_runs``). A start knows the runs of a dead server by
its ``ServerSign``, which PostgreSQL drops with the server's connection.

Only reads, with the parts that already do so: ``show`` is a command run
(``netcontrol/routes/command_runs.py``), which keeps the output and masks it
for whoever reads it; ``check`` and ``poll`` are the readings of the running
state checks; ``path`` reads a stored path test run and starts no trace. A
summary and a finding never hold text a device printed, nor the name or
address of a hop: they have no masking of their own.
"""

from __future__ import annotations

import asyncio
import ipaddress
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import HTTPException

from netcontrol import running_checks as rc
from netcontrol.diagnosis_runbooks import FAIL, NOT_READ, PASS, follow
from netcontrol.drivers import get_driver, supports_cli
from netcontrol.routes import command_runs, icmp, running_checks as live_checks
from netcontrol.service_status import parse_utc
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.diagnosis")

# The longest a run may take.
RUN_SECONDS = 600
# How often a server looks whether it still holds its sign.
SIGN_CHECK_SECONDS = 5.0
# A polled value counts for this many poll intervals: one poll may be missed.
POLL_INTERVALS = 2
PATH_RUN_MINUTES = 15
# How far back the address of a hop that is silent now is looked for.
HOP_HISTORY = timedelta(days=7)

TOO_LONG = f"The run was stopped because it took more than {RUN_SECONDS // 60} minutes."
STOPPED = "Plexus was stopped or restarted before the run finished."
BROKE = "The run was stopped by an unexpected error; see the server log."

SLOT_FULL = "Too many command runs are in progress; this step was not run"
STEP_BROKE = "This step could not be run; see the server log"
NO_TOOL = "The check could not run on this server"
NO_CHECK = "This device type cannot be read for this check"
NO_ADDRESS = "The device has no IP address to ping"
NO_PATH_RUN = "Run the path test first, then start this diagnosis again"
PATH_ERROR = "The newest run of the path test could not be made"
NO_SILENT_HOP = "Every hop of the path test replied"
UNKNOWN_HOP = "No earlier run of the path test saw the address of the hop that is silent"

_tasks: set[asyncio.Future[Any]] = set()
_sign: ServerSign | None = None


@dataclass(frozen=True)
class DiagnosisRun:
    """A stored run and what it needs. ``credential`` is None when no step
    signs in; ``deferred``: it is not the starting user's own."""

    id: int
    runbook: dict
    host: dict
    user: str
    credential: dict | None = None
    deferred: bool = False
    alert_id: int | None = None
    path_test_id: int | None = None


@dataclass(frozen=True)
class Outcome:
    result: str
    summary: str
    path_run_id: int | None = None


def signs_in(runbook: dict) -> bool:
    return any(step["kind"] in ("show", "check") for step in runbook["steps"])


def reads_path(runbook: dict) -> bool:
    return any(step["kind"] == "path" for step in runbook["steps"])


# ── The steps ────────────────────────────────────────────────────────────────


def _show_outcome(device: dict | None) -> Outcome:
    """The result of a ``show`` step from its command run's device: the worst
    of its commands. A command is read or not; nothing is expected of it."""
    outputs = (device or {}).get("outputs") or []
    unread = [output for output in outputs if output["status"] != "ok"]
    if outputs and not unread:
        return Outcome(PASS, f"{len(outputs)} {'command' if len(outputs) == 1 else 'commands'} read")
    # The errors are the command runner's own sentences, not the device's text.
    said = "; ".join(f"{output['command']}: {output['error']}" for output in unread)
    return Outcome(NOT_READ, said or (device or {}).get("error") or STEP_BROKE)


def _show_plan(device_type: str, params: dict) -> tuple[list[str], list[str]]:
    send, refused = command_runs.plan_host(device_type, [], params["commands"])
    named = get_driver(device_type).show_commands.topic_commands(params.get("topics") or [])
    return list(dict.fromkeys([*named, *send])), refused


def conclusive_outcomes(step: dict, device_type: str) -> tuple[str, ...]:
    """Branches a completed read can take on this type, excluding NOT_READ."""
    kind, params = step["kind"], step["params"]
    if kind in ("show", "check"):
        if not supports_cli(device_type) or not get_driver(device_type).show_commands.allowed:
            return ()
        if kind == "show":
            send, refused = _show_plan(device_type, params)
            # A show has no comparison. Even one refused command makes it unread.
            return (PASS,) if send and not refused else ()
        if not rc.applies(params, device_type):
            return ()
    return (PASS, FAIL) if kind in ("check", "poll", "ping", "path") else ()


async def _show(run: DiagnosisRun, position: int, params: dict) -> Outcome:
    send, refused = _show_plan(run.host.get("device_type") or "", params)
    credential = run.credential or {}
    reason = command_runs.skip_reason(run.host, send, credential, deferred=run.deferred)
    if reason:
        return Outcome(NOT_READ, reason)
    try:
        await command_runs.require_run_slot()
    except HTTPException:
        return Outcome(NOT_READ, SLOT_FULL)
    command_run_id, hosts = await db.create_command_run(
        name=f"Diagnosis: {run.runbook['name']}",
        group_id=None,
        sets=[],
        commands=list(dict.fromkeys([*send, *refused])),
        created_by=run.user,
        hosts=[run.host],
        alert_id=run.alert_id,
    )
    if not await db.set_diagnosis_step_command_run(run.id, position, command_run_id):
        await db.finish_command_run(command_run_id)  # cancelled just now: send nothing
        return Outcome(NOT_READ, STEP_BROKE)
    run_host_id = hosts[int(run.host["id"])]
    # Shielded: when this run is cut off, the command run still closes itself.
    await asyncio.shield(command_runs.launch(command_run_id, [(run_host_id, run.host, send, refused)], credential))
    return _show_outcome(await db.get_command_run_host(command_run_id, run_host_id=run_host_id))


async def _check(run: DiagnosisRun, params: dict) -> Outcome:
    check = {**params, "id": 0}
    credential = run.credential or {}
    if not rc.applies(check, run.host.get("device_type")):
        return Outcome(NOT_READ, NO_CHECK)
    reason = command_runs.skip_reason(run.host, ["-"], credential, deferred=run.deferred)
    if reason:
        return Outcome(NOT_READ, reason)
    login = {**credential, "secret": credential.get("secret") or ""}
    # A run cancelled while it waited for a session signs in to nothing.
    readings = await live_checks.read_live(run.host, [check], login, wanted=lambda: db.touch_diagnosis_run(run.id))
    return _judged(check, readings[0])


def _judged(check: dict, reading: rc.Reading) -> Outcome:
    result = {rc.PASS: PASS, rc.FAIL: FAIL}.get(rc.verdict(check, reading), NOT_READ)
    return Outcome(result, rc.describe(check, reading))


async def _poll(run: DiagnosisRun, params: dict) -> Outcome:
    metric = params["metric"]
    host_id = int(run.host["id"])
    hosts = await db.running_check_hosts(host_id=host_id)  # none when it is not monitored
    readings = await live_checks.newest_readings(metric, hosts, datetime.now(UTC), POLL_INTERVALS)
    check = {**params, "read": "metric", "params": {"metric": metric}}
    return _judged(check, readings.get(host_id) or rc.Reading(None, live_checks.NO_SAMPLE))


async def _silent_hop(test_id: int) -> tuple[int, str] | None:
    """The first hop that did not reply in the newest run of the path test:
    its number, and its address as an earlier run saw it (or empty)."""
    runs = await db.list_path_test_runs(test_id, datetime.now(UTC) - HOP_HISTORY)
    if not runs:
        return None
    ttl = next((int(hop["ttl"]) for hop in runs[0]["hops"] if not hop.get("address")), None)
    if ttl is None:
        return None
    seen = (hop["address"] for run in runs for hop in run["hops"] if int(hop["ttl"]) == ttl and hop.get("address"))
    return ttl, next(seen, "")


async def _ping(run: DiagnosisRun, params: dict) -> Outcome:
    if params["target"] == "device":
        name, address, missing = "The device", str(run.host.get("ip_address") or ""), NO_ADDRESS
    else:
        hop = await _silent_hop(run.path_test_id) if run.path_test_id is not None else None
        if hop is None:
            return Outcome(NOT_READ, NO_SILENT_HOP)
        name, address, missing = f"Hop {hop[0]}", hop[1], UNKNOWN_HOP
    try:
        address = str(ipaddress.ip_address(address.strip()))
    except ValueError:
        return Outcome(NOT_READ, missing)
    said = await icmp.ping_host(address)
    if said["error"]:
        LOGGER.warning("diagnosis run %s: ping could not run", run.id)
        return Outcome(NOT_READ, NO_TOOL)
    counted = f"{said['packets_received']} of {said['packets_sent']} pings"
    if said["alive"]:
        return Outcome(PASS, f"{name} answered {counted}")
    return Outcome(FAIL, f"{name} answered {counted}, expected at least 1")


async def _path(run: DiagnosisRun) -> Outcome:
    now = datetime.now(UTC)
    since = now - timedelta(minutes=PATH_RUN_MINUTES)
    runs = await db.list_path_test_runs(run.path_test_id, since, limit=1) if run.path_test_id is not None else []
    if not runs:
        return Outcome(NOT_READ, NO_PATH_RUN)
    newest = runs[0]
    path_run_id = int(newest["id"])
    if newest["status"] not in ("reached", "unreached"):
        return Outcome(NOT_READ, PATH_ERROR, path_run_id)
    at = parse_utc(newest["started_at"]) or now
    minutes = max(0, int((now - at).total_seconds() // 60))
    ago = "less than a minute ago" if not minutes else f"{minutes} {'minute' if minutes == 1 else 'minutes'} ago"
    if newest["status"] == "reached":
        return Outcome(PASS, f"The path test reached its target {ago}", path_run_id)
    return Outcome(FAIL, f"The path test did not reach its target {ago}", path_run_id)


async def _read(run: DiagnosisRun, position: int, step: dict) -> Outcome:
    """What a step finds; a step that breaks is not read."""
    kind, params = step["kind"], step["params"]
    try:
        if kind == "show":
            return await _show(run, position, params)
        if kind == "check":
            return await _check(run, params)
        if kind == "poll":
            return await _poll(run, params)
        if kind == "ping":
            return await _ping(run, params)
        if kind == "path":
            return await _path(run)
    except Exception as exc:  # noqa: BLE001 - one step must not end the run
        LOGGER.warning("diagnosis run %s: step %s failed: %s", run.id, position, type(exc).__name__)
    return Outcome(NOT_READ, STEP_BROKE)


# ── The run ──────────────────────────────────────────────────────────────────


async def _walk(run: DiagnosisRun) -> None:
    """Follow the steps to a finding; stops when the run was ended (it was
    cancelled) meanwhile."""
    position = 1
    while True:
        step = run.runbook["steps"][position - 1]
        if not await db.start_diagnosis_step(run.id, position):
            return
        found = await _read(run, position, step)
        if not await db.finish_diagnosis_step(
            run.id, position, found.result, found.summary, path_run_id=found.path_run_id
        ):
            return
        leads_to = follow(run.runbook, position, found.result)
        if isinstance(leads_to, str):
            text = f"{run.runbook['findings'][leads_to]} Step {position} ({step['label']}): {found.summary}."
            await db.finish_diagnosis_run(run.id, "finished", leads_to, text)
            return
        position = leads_to


async def _interrupt(run_id: int, text: str) -> None:
    try:
        await db.finish_diagnosis_run(run_id, "interrupted", "interrupted", text)
    except Exception as exc:  # noqa: BLE001 - it is closed once it is stale
        LOGGER.warning("diagnosis run %s: not closed: %s", run_id, type(exc).__name__)


async def _heartbeat(run_id: int) -> None:
    while True:
        await asyncio.sleep(db.COMMAND_RUN_HEARTBEAT_SECONDS)
        try:
            await db.touch_diagnosis_run(run_id)
        except Exception as exc:  # noqa: BLE001 - the next beat tries again
            LOGGER.warning("diagnosis run %s: heartbeat failed: %s", run_id, type(exc).__name__)


async def execute(run: DiagnosisRun) -> None:
    """Run the steps and end the run, whatever happens."""
    beat = asyncio.ensure_future(_heartbeat(run.id))
    limit = asyncio.timeout(RUN_SECONDS)
    try:
        async with limit:
            await _walk(run)
    except asyncio.CancelledError:
        await _interrupt(run.id, STOPPED)
        raise
    except Exception as exc:  # noqa: BLE001 - the run must end
        if not limit.expired():
            LOGGER.warning("diagnosis run %s failed: %s", run.id, type(exc).__name__)
        await _interrupt(run.id, TOO_LONG if limit.expired() else BROKE)
    finally:
        beat.cancel()


class ServerSign:
    """The lock that says this server is alive. It is taken again when its
    database connection drops."""

    def __init__(self) -> None:
        self.name = uuid.uuid4().hex
        self.shown = False
        self._lock = db.SessionLock(db.SERVER_LOCK_SPACE, self.name)
        self._keeper: asyncio.Future[None] | None = None

    async def start(self) -> None:
        await self._show()
        self._keeper = supervise_task(asyncio.ensure_future(self._keep()), "diagnosis server sign")

    async def _show(self) -> None:
        try:
            if not await self._lock.held():
                self.shown = False
                await self._lock.acquire()
            self.shown = True
        except Exception as exc:  # noqa: BLE001 - tried again; until then runs only go stale
            LOGGER.warning("diagnosis: this server's sign was not taken: %s", type(exc).__name__)

    async def _keep(self) -> None:
        while True:
            await asyncio.sleep(SIGN_CHECK_SECONDS)
            await self._show()

    async def stop(self) -> None:
        self.shown = False
        if self._keeper is not None:
            self._keeper.cancel()
            await asyncio.gather(self._keeper, return_exceptions=True)
        await self._lock.release()


def server_name() -> str:
    """What a run made here is stored with: this server's sign, or empty
    while it has none (the run is then closed only once it is stale)."""
    return _sign.name if _sign is not None and _sign.shown else ""


async def start() -> ServerSign:
    """At start-up: close the runs of servers that are gone, and show that
    this one is there. The caller stops the sign after ``stop``."""
    global _sign
    await db.close_stale_diagnosis_runs(starting=True)
    _sign = ServerSign()
    await _sign.start()
    return _sign


def launch(run: DiagnosisRun) -> asyncio.Future[None]:
    """Start ``execute`` on its own and return its task."""
    return supervise_task(asyncio.ensure_future(execute(run)), f"diagnosis run {run.id}", group=_tasks)


async def stop() -> None:
    """At shutdown: end the runs of this server as interrupted."""
    tasks = list(_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
