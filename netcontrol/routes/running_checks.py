"""Checks of running state: the API, the scheduler, the run on an alert and
the alerts of a failure (``/api/monitoring/running-checks``;
docs/monitoring.md "Running state checks").

What a check reads, compares and says is ``netcontrol.running_checks``;
storage is ``routes.db.running_checks``.

Gated where the router is mounted: ``monitoring``, changes
``monitoring.write``. A check that signs in to devices (every reading but
``metric``) also needs ``jobs.write`` to create, change or run, as the
command runner does. Object scope: a check follows the host or group it
targets, like an alert rule (``MONITORING_RULE``; one for every device is
read by all and changed by unrestricted callers), and its results are those
of the caller's readable hosts.

Runs: ``running_check_loop`` claims the due checks while monitoring is on,
**Run now** one of them, and ``on_alert_raised`` (the hook of every new
alert) those that name the alert, on the alert's device only. Either way
``run_checks`` opens one session per device for all of its checks, with the
service credential and only to a confirmed address, as unattended collection
does; only commands on the driver's allow list are sent, and no text a
device printed is stored.

A failure raises one alert per check and device, held by an acknowledgement
and resolved when the check passes. A device that could not be read is
``unread``: it raises and resolves nothing.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db
from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import netcontrol.routes.state as state
from netcontrol import (
    health_checks,
    measured_values,
    monitoring_mode,
    poll_schedule,
    poll_staleness,
    qos_health,
    remote_pollers,
    running_checks as rc,
)
from netcontrol.drivers import registered_device_types
from netcontrol.executors import run_long_blocking
from netcontrol.managed_targets import unattended_credential
from netcontrol.object_scope import filter_rows, group_filter, require_new_row, require_row, scoped
from netcontrol.routes.command_runs import READ_TIMEOUT_SECONDS, failure_text, skip_reason
from netcontrol.routes.metrics_engine import CUSTOM_METRIC_PREFIX, FIREWALL_METRICS, UPS_METRICS
from netcontrol.routes.monitoring import MONITORING_RULE, require_rule_change
from netcontrol.routes.shared import _audit, _corr_id, _read_show_commands, _session_user, caller_features, device_login
from netcontrol.service_status import iso_z, parse_utc
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging, increment_metric, redact_value

LOGGER = configure_logging("plexus.running_checks")

router = APIRouter(prefix="/api/monitoring/running-checks")

NOT_FOUND = "Check not found"
MAX_CHECKS = 200
TICK_SECONDS = 15.0
# Sessions at once for checks (scheduled, run now, on an alert and in a
# diagnosis), in this process.
HOST_CONCURRENCY = 8
# The shortest schedule of a check that signs in, and of one that does not.
MIN_LIVE_INTERVAL, MIN_METRIC_INTERVAL, MAX_INTERVAL = 300, 60, 604_800
# A flapping alert runs a check on a device at most this often, and no more
# than so many runs wait at once.
ALERT_GAP_SECONDS = 60.0
ALERT_WAITING = 50

NO_CREDENTIAL = "No service credential is set, so Plexus cannot sign in"
NOT_FULL = "The device's monitoring mode is not Full, so Plexus does not sign in to it"
REMOTE = "A remote poller reads this device; Plexus does not sign in to it from here"
NO_SAMPLE = "The last polls did not read this value"
NOT_WANTED = "The device was not signed in to: the run had ended"

_gate = asyncio.Semaphore(HOST_CONCURRENCY)
_tasks: set[asyncio.Future[Any]] = set()
_alert_tasks: set[asyncio.Future[Any]] = set()
# The checks with a whole run going on in this process.
_running: set[int] = set()
# (check id, host id) -> when an alert last started it (``time.monotonic``).
_alert_starts: dict[tuple[int, int], float] = {}


class RunningCheckBody(BaseModel):
    """``host_id``, ``group_id`` or neither (every device).
    ``interval_seconds`` 0: on the alerts named only."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    enabled: bool = True
    host_id: int | None = None
    group_id: int | None = None
    read: str = Field(max_length=20)
    params: dict[str, Any] = Field(default_factory=dict)
    operator: str = Field(default=">=", max_length=2)
    expected: float = Field(default=1, ge=0, le=1e15, allow_inf_nan=False)
    severity: str = Field(default="warning", pattern=r"^(info|warning|critical)$")
    interval_seconds: int = Field(default=900, ge=0, le=MAX_INTERVAL)
    on_alerts: list[str] = Field(default_factory=list, max_length=10)


# A change of one of these makes the stored results another check's.
_CHECK_FIELDS = ("enabled", "host_id", "group_id", "read", "params", "operator", "expected", "severity")


def known_metric(metric: str) -> bool:
    """Whether polls store a whole-device value under this name."""
    return (
        metric in rc.POLL_METRICS
        or metric in health_checks.METRICS
        or metric in qos_health.METRICS
        or metric in measured_values.METRICS
        or metric in UPS_METRICS
        or metric in FIREWALL_METRICS
        or (metric.startswith(CUSTOM_METRIC_PREFIX) and len(metric) > len(CUSTOM_METRIC_PREFIX))
    )


# ── Running ──────────────────────────────────────────────────────────────────


async def _record(check: dict, host: dict, reading: rc.Reading, run_on: str, at: datetime) -> str:
    """Store one result and raise or resolve its alert; the status."""
    status = rc.verdict(check, reading)
    detail = rc.describe(check, reading)
    host_id = int(host["id"])
    stored = await db.record_running_check_result(
        check, host_id, status=status, value=reading.value, detail=detail, run_on=run_on, checked_at=at
    )
    if not stored or status == rc.UNREAD:
        return status
    key = rc.alert_key(check["id"], host_id)
    if status == rc.PASS:
        await db.resolve_monitoring_alerts(key, "auto-resolved (check passes)")
        return status
    metric = rc.alert_metric(check["id"])
    if await db.is_alert_suppressed(host_id, metric, host.get("group_id")):
        return status
    await db.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type=rc.ALERT_TYPE,
        metric=metric,
        message=f"{check['name']}: {detail}",
        severity=check["severity"],
        value=reading.value,
        threshold=float(check["expected"]),
        dedup_key=key,
        hostname=str(host.get("hostname") or ""),
        cooldown_minutes=state.default_cooldown_minutes(),
        hold_acknowledged=True,
    )
    return status


async def _record_safely(check: dict, host: dict, reading: rc.Reading, run_on: str, at: datetime) -> None:
    try:
        await _record(check, host, reading, run_on, at)
    except Exception as exc:  # noqa: BLE001 - one result must not end the run
        LOGGER.warning("running check %s: host %s not stored: %s", check["id"], host["id"], type(exc).__name__)


async def newest_readings(metric: str, hosts: list[dict], now: datetime, intervals: int) -> dict[int, rc.Reading]:
    """The newest polled value of ``metric`` of each host (rows of
    ``db.running_check_hosts``). A sample older than ``intervals`` of the
    host's poll intervals is not its state now."""
    config, defaults = state.MONITORING_CONFIG, state.MONITORING_DEFAULTS
    floor = poll_schedule.floor_of(config)
    default = poll_schedule.global_interval(config, defaults["interval_seconds"])
    ages = {
        int(h["id"]): intervals
        * poll_schedule.effective_interval(
            h.get("poll_interval_seconds"), h.get("group_poll_interval_seconds"), default, floor
        )[0]
        for h in hosts
    }
    if not ages:
        return {}
    since = now - timedelta(seconds=max(ages.values()))
    values = await db.get_newest_metric_values(metric, ages, since)
    pair = rc.ZERO_MAY_BE_UNREAD.get(metric)
    others = await db.get_newest_metric_values(pair, ages, since) if pair else {}
    readings = {}
    for host_id in ages:
        sample = values.get(host_id)
        at = parse_utc(sample["sampled_at"]) if sample else None
        if sample is None or at is None or (now - at).total_seconds() > ages[host_id]:
            readings[host_id] = rc.Reading(None, NO_SAMPLE)
        elif metric in rc.ZERO_MAY_BE_UNREAD and not sample["value"] and not (others.get(host_id) or {}).get("value"):
            readings[host_id] = rc.Reading(None, NO_SAMPLE)
        else:
            readings[host_id] = rc.Reading(float(sample["value"]))
    return readings


async def _check_metric(check: dict, hosts: list[dict], run_on: str) -> None:
    """A ``metric`` check on every host from the samples the polls stored."""
    now = datetime.now(UTC)
    readings = await newest_readings(check["params"]["metric"], hosts, now, poll_staleness.after_intervals())
    for host in hosts:
        await _record_safely(check, host, readings[int(host["id"])], run_on, now)


async def read_live(
    host: dict, checks: list[dict], credential: dict, *, wanted: Callable[[], Awaitable[bool]] | None = None
) -> dict[int, rc.Reading]:
    """The reading of each live check of one device, over one session. It waits
    while ``HOST_CONCURRENCY`` sessions are open; ``wanted`` is asked after the
    wait, and no session is opened when it says no."""
    device_type = host.get("device_type")

    def then(outputs: dict[str, tuple[str, str]]) -> tuple[str, ...]:
        more = (c for check in checks for c in rc.more_commands(check, device_type, outputs))
        return tuple(dict.fromkeys(c for c in more if c not in outputs))

    commands = tuple(dict.fromkeys(c for check in checks for c in rc.commands_for(check, device_type)))
    try:
        gate = _gate
        await gate.acquire()
        session = None
        try:
            if wanted is not None and not await wanted():
                return {check["id"]: rc.Reading(None, NOT_WANTED) for check in checks}
            session = asyncio.ensure_future(
                run_long_blocking(
                    "ssh",
                    _read_show_commands,
                    host,
                    credential,
                    commands,
                    read_timeout=READ_TIMEOUT_SECONDS,
                    then=then,
                    # The allow list checked is the inventory type's: no other is tried.
                    autodetect=False,
                    enable_optional=True,
                )
            )
        finally:
            if session is None:
                gate.release()
        # The thread outlives a cancelled caller, and so does its session: the
        # slot is free only when the thread ends.
        session.add_done_callback(lambda _done: gate.release())
        outputs = await asyncio.shield(session)
    except Exception as exc:  # noqa: BLE001 - the device is not read; its checks say so
        LOGGER.warning("running checks: host %s not read: %s", host["id"], type(exc).__name__)
        return {check["id"]: rc.Reading(None, failure_text(exc)) for check in checks}

    def read_all() -> dict[int, rc.Reading]:
        found = {}
        for check in checks:
            try:
                found[check["id"]] = rc.measure(check, device_type, outputs)
            except Exception as exc:  # noqa: BLE001 - an answer no parser expected
                LOGGER.warning(
                    "running check %s: host %s not understood: %s", check["id"], host["id"], type(exc).__name__
                )
                found[check["id"]] = rc.Reading(None, "The device's answer could not be read")
        return found

    return await asyncio.to_thread(read_all)


async def _sign_in() -> tuple[dict | None, str]:
    """The service credential, or why there is none to use."""
    credential = await unattended_credential()
    if credential is None:
        return None, NO_CREDENTIAL
    try:
        device_login(credential)
    except RuntimeError as exc:
        # Written for the user by routes.crypto; holds no secret.
        return None, f"Credential check failed: {exc}"
    return {**credential, "secret": credential.get("secret") or ""}, ""


async def run_checks(checks: list[dict], run_on: str, *, only_host_id: int | None = None) -> None:
    """Run these checks now on the devices they cover (``only_host_id``: on
    that one), store the results and raise and resolve their alerts. A run on
    every device also drops the results and alerts of devices no longer
    covered. ``run_on``: ``schedule``, ``manual`` or ``alert``."""
    live: dict[int, tuple[dict, list[dict]]] = {}
    for check in checks:
        covered = await db.running_check_hosts(
            host_id=check["host_id"], group_id=check["group_id"], only_host_id=only_host_id
        )
        hosts = [h for h in covered if rc.applies(check, h.get("device_type"))]
        if only_host_id is None:
            gone = await db.prune_running_check_results(check, [int(h["id"]) for h in hosts])
            await db.resolve_alerts_of_metric(
                rc.ALERT_TYPE, rc.alert_metric(check["id"]), "auto-resolved (device no longer checked)", host_ids=gone
            )
        if check["read"] == "metric":
            await _check_metric(check, hosts, run_on)
            continue
        for host in hosts:
            live.setdefault(int(host["id"]), (host, []))[1].append(check)
    if not live:
        return
    credential, no_credential = await _sign_in()
    remote, _pollers = await remote_pollers.assigned_pollers([host for host, _checks in live.values()])

    async def one(host: dict, its_checks: list[dict]) -> None:
        if host["effective_mode"] != monitoring_mode.MODE_FULL:
            reason = NOT_FULL
        elif int(host["id"]) in remote:
            reason = REMOTE
        elif credential is None:
            reason = no_credential
        else:
            reason = skip_reason(host, ["-"], credential, deferred=True)
        if reason or credential is None:
            readings = {check["id"]: rc.Reading(None, reason) for check in its_checks}
        else:
            readings = await read_live(host, its_checks, credential)
        at = datetime.now(UTC)
        for check in its_checks:
            await _record_safely(check, host, readings[check["id"]], run_on, at)

    await asyncio.gather(*(one(host, its_checks) for host, its_checks in live.values()))


def _start(checks: list[dict], run_on: str) -> asyncio.Future:
    """Run whole checks in a task of their own; they are ``_running`` until
    it ends."""
    ids = {int(check["id"]) for check in checks}
    _running.update(ids)

    async def run() -> None:
        try:
            await run_checks(checks, run_on)
        finally:
            _running.difference_update(ids)

    return supervise_task(asyncio.ensure_future(run()), f"running checks {sorted(ids)}", group=_tasks)


async def run_due_checks() -> asyncio.Future | None:
    """Claim the checks that are due and start them together, so a device
    with several is signed in to once. Returns the task (None: none due);
    the loop does not wait for it."""
    due = await db.claim_due_running_checks(datetime.now(UTC), _running)
    return _start(due, "schedule") if due else None


async def running_check_loop() -> None:
    """Background loop: run the due checks while monitoring is enabled."""
    while True:
        try:
            await asyncio.sleep(TICK_SECONDS + random.uniform(0, 1))
            if state.MONITORING_CONFIG.get("enabled"):
                await run_due_checks()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop never dies
            LOGGER.warning("running check scheduler failure: %s", redact_value(type(exc).__name__))
            await asyncio.sleep(30)


# ── When an alert is raised ──────────────────────────────────────────────────


async def alert_names(alert: dict) -> set[str]:
    """What an alert goes by, lower case: its metric, its type and the name
    of the alert rule that raised it."""
    names = {str(alert.get("metric") or ""), str(alert.get("alert_type") or "")}
    if alert.get("rule_id") is not None:
        rule = await db.get_alert_rule(int(alert["rule_id"]))
        names.add(" ".join(str((rule or {}).get("name") or "").split()))
    return {name.lower() for name in names if name}


def _may_start(check_id: int, host_id: int, now: float) -> bool:
    for known in [k for k, at in _alert_starts.items() if now - at >= ALERT_GAP_SECONDS]:
        del _alert_starts[known]
    if (check_id, host_id) in _alert_starts:
        return False
    _alert_starts[(check_id, host_id)] = now
    return True


async def on_alert_raised(alert: dict) -> None:
    """The hook of every new alert: start the checks that name it, on its
    device. A check's own alert starts none. Returns at once."""
    if (
        alert.get("host_id") is None
        or alert.get("alert_type") == rc.ALERT_TYPE
        or not state.MONITORING_CONFIG.get("enabled")
    ):
        return
    checks = await db.list_alert_running_checks()
    if not checks:
        return
    names, host_id = await alert_names(alert), int(alert["host_id"])
    wanted = [check for check in checks if rc.runs_on(check, names)]
    if not wanted:
        return
    if len(_alert_tasks) >= ALERT_WAITING:
        LOGGER.warning("alert %s: running checks not run, too many alerts at once", alert["alert_id"])
        increment_metric("running_checks.over_limit")
        return
    now = time.monotonic()
    wanted = [check for check in wanted if _may_start(int(check["id"]), host_id, now)]
    if wanted:
        supervise_task(
            asyncio.ensure_future(run_checks(wanted, "alert", only_host_id=host_id)),
            f"alert {alert['alert_id']} running checks",
            group=_alert_tasks,
        )


# ── API ──────────────────────────────────────────────────────────────────────


def _payload(check: dict) -> dict[str, Any]:
    times = ("last_run_at", "last_checked_at", "created_at", "updated_at")
    shown = {key: iso_z(value) if key in times else value for key, value in check.items() if key != "revision"}
    return {**shown, "alert_metric": rc.alert_metric(check["id"]), "running": int(check["id"]) in _running}


async def _require_live_right(request: Request, *checks: dict) -> None:
    """403 unless the caller may have Plexus sign in to devices."""
    if all(check["read"] == "metric" for check in checks):
        return
    features = await caller_features(request)
    if features is not None and not {"jobs", "jobs.write"} <= features:
        raise HTTPException(403, "A check that signs in to devices needs Modify access to Jobs ('jobs.write')")


async def _checked(values: dict[str, Any]) -> dict[str, Any]:
    """A check's fields from a request, checked; 400 with what is wrong."""
    try:
        fields = RunningCheckBody.model_validate(values).model_dump()
        fields["name"] = fields["name"].strip()
        if not fields["name"]:
            raise ValueError("name: Type a name")
        fields["params"] = rc.clean_params(fields["read"], fields["params"])
        rc.clean_expected(fields["read"], fields["params"], fields["operator"], fields["expected"])
    except ValidationError as exc:
        first = exc.errors()[0]
        raise HTTPException(400, f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}") from exc
    except ValueError as exc:
        # Written for the user by netcontrol.running_checks.
        raise HTTPException(400, str(exc)) from exc
    fields["on_alerts"] = rc.clean_alert_names(fields["on_alerts"])
    if fields["host_id"] is not None:
        fields["group_id"] = None
    interval, live = fields["interval_seconds"], fields["read"] in rc.LIVE_READS
    least = MIN_LIVE_INTERVAL if live else MIN_METRIC_INTERVAL
    if interval and interval < least:
        raise HTTPException(400, f"The shortest schedule of this check is {least} seconds")
    if not interval and not fields["on_alerts"]:
        raise HTTPException(400, "Set a schedule, name an alert to run on, or both")
    if not live and not known_metric(fields["params"]["metric"]):
        raise HTTPException(400, "metric: No poll stores a value under this name")
    return fields


async def _require_readable_type(fields: dict[str, Any]) -> None:
    """400 for a check none of its devices can be read for."""
    if fields["host_id"] is not None or fields["group_id"] is not None:
        hosts = await db.running_check_hosts(host_id=fields["host_id"], group_id=fields["group_id"])
        types = {str(host.get("device_type") or "") for host in hosts}
    else:
        types = set(registered_device_types())
    if types and not any(rc.applies(fields, device_type) for device_type in types):
        raise HTTPException(
            400,
            "The command is not on the allow list of any device this check covers"
            if fields["read"] == "command"
            else "This is not read on the type of any device this check covers",
        )


@router.get("")
@scoped("list")
async def list_checks(request: Request) -> list[dict]:
    """The checks the caller may read, with the counts of their devices."""
    rows = await db.list_running_checks(group_ids=(await group_filter(request)).get("group_ids"))
    return [_payload(row) for row in await filter_rows(MONITORING_RULE.name, rows, request)]


@router.post("", status_code=201)
@scoped("create")
async def create_check(body: RunningCheckBody, request: Request) -> dict:
    fields = await _checked(body.model_dump())
    await require_new_row(request, MONITORING_RULE.name, {k: fields[k] for k in ("host_id", "group_id")})
    await _require_live_right(request, fields)
    if fields["host_id"] is not None and await db.get_host(fields["host_id"]) is None:
        raise HTTPException(400, "host_id: no such device")
    if fields["group_id"] is not None and await db.get_group(fields["group_id"]) is None:
        raise HTTPException(400, "group_id: no such inventory group")
    await _require_readable_type(fields)
    if await db.count_running_checks() >= MAX_CHECKS:
        raise HTTPException(400, f"At most {MAX_CHECKS} checks")
    user = _session_user(request)
    check_id = await db.create_running_check(fields, user)
    await _audit(
        "monitoring",
        "running_check.created",
        user=user,
        detail=f"id={check_id} name='{fields['name']}' read={fields['read']}",
        correlation_id=_corr_id(request),
    )
    return await _stored(check_id)


async def _stored(check_id: int) -> dict:
    check = await db.get_running_check(check_id)
    if check is None:
        raise HTTPException(404, NOT_FOUND)
    return _payload(check)


@router.put("/{check_id}")
@scoped("rule")
async def update_check(check_id: int, request: Request, body: dict[str, Any] = Body(...)) -> dict:
    """Change the fields sent. A change of what is checked drops the results
    and resolves the alerts; the check then runs at once."""
    row = await db.get_running_check(check_id)
    current = await require_rule_change(request, row, {}, not_found=NOT_FOUND)
    stored = {name: current[name] for name in RunningCheckBody.model_fields}
    fields = await _checked({**stored, **body})
    await _require_live_right(request, stored, fields)
    moved = {k: fields[k] for k in ("host_id", "group_id")}
    if moved != {k: stored[k] for k in moved}:
        await require_new_row(request, MONITORING_RULE.name, moved)
        if moved["host_id"] is not None and await db.get_host(moved["host_id"]) is None:
            raise HTTPException(400, "host_id: no such device")
        if moved["group_id"] is not None and await db.get_group(moved["group_id"]) is None:
            raise HTTPException(400, "group_id: no such inventory group")
    reset = any(fields[name] != stored[name] for name in _CHECK_FIELDS)
    if reset and fields["enabled"]:
        await _require_readable_type(fields)
    if not await db.update_running_check(check_id, fields, reset=reset):
        raise HTTPException(404, NOT_FOUND)
    if reset:
        await db.resolve_alerts_of_metric(rc.ALERT_TYPE, rc.alert_metric(check_id), "auto-resolved (check changed)")
    await _audit(
        "monitoring",
        "running_check.updated",
        user=_session_user(request),
        detail=f"id={check_id} name='{fields['name']}' enabled={fields['enabled']}",
        correlation_id=_corr_id(request),
    )
    return await _stored(check_id)


@router.delete("/{check_id}")
@scoped("rule")
async def delete_check(check_id: int, request: Request) -> dict:
    current = await require_rule_change(request, await db.get_running_check(check_id), {}, not_found=NOT_FOUND)
    await db.delete_running_check(check_id)
    resolved = await db.resolve_alerts_of_metric(
        rc.ALERT_TYPE, rc.alert_metric(check_id), "auto-resolved (check deleted)"
    )
    await _audit(
        "monitoring",
        "running_check.deleted",
        user=_session_user(request),
        detail=f"id={check_id} name='{current['name']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "alerts_resolved": resolved}


@router.get("/{check_id}/results")
@scoped("rule")
async def list_results(check_id: int, request: Request) -> dict:
    """The newest result on each readable device, failures first."""
    check = await require_row(request, MONITORING_RULE.name, await db.get_running_check(check_id), not_found=NOT_FOUND)
    rows = await db.list_running_check_results(check_id, group_ids=(await group_filter(request)).get("group_ids"))
    results = [{**r, "checked_at": iso_z(r["checked_at"]), "status_since": iso_z(r["status_since"])} for r in rows]
    return {"check": _payload(check), "results": results}


@router.post("/{check_id}/run", status_code=202)
@scoped("rule")
async def run_check(check_id: int, request: Request) -> dict:
    """Run the check now on every device it covers; answers at once."""
    check = await require_rule_change(request, await db.get_running_check(check_id), {}, not_found=NOT_FOUND)
    await _require_live_right(request, check)
    if not check["enabled"]:
        raise HTTPException(409, "The check is disabled: enable it first")
    if check_id in _running:
        raise HTTPException(409, "The check is already running")
    _start([check], "manual")
    await _audit(
        "monitoring",
        "running_check.run",
        user=_session_user(request),
        detail=f"id={check_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}
