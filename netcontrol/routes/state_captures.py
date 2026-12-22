"""State captures: what devices held before and after a change
(``/api/state-captures``; docs/deployments.md "State before and after").

A capture signs in to each device once, sends the read-only commands of its
platform and stores its routes, routing neighbors, interface states and MAC
and ARP counts (``netcontrol/device_state.py``). Two captures are compared
device by device.

Feature ``deployments`` (taking one on demand: ``deployments.write``), gated
where the router is mounted. Object scope: a capture goes only to hosts the
caller may change, like a command run; a caller reads the hosts of a capture
in their own inventory groups. A deployment takes its own captures through
``capture_for_deployment``; ``netcontrol/routes/deployments.py`` shows and
judges them, and here they are listed for its creator and admins only, who
may open the deployment.

The credential, the address rule and the targets are those of the command
runner (``command_runs.py``), whose parts this module uses.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

import netcontrol.routes.state as app_state
from netcontrol.device_state import (
    ALL_AREAS,
    BASE_AREAS,
    compare_states,
    first_commands,
    parse_state,
    route_commands,
    summarise,
)
from netcontrol.drivers import get_driver
from netcontrol.executors import run_long_blocking
from netcontrol.object_scope import request_scope, scoped
from netcontrol.routes.command_runs import (
    MAX_HOSTS,
    READ_TIMEOUT_SECONDS,
    RUN_HOST_NOT_FOUND,
    caller_name,
    failure_text,
    readable_groups,
    sign_in,
    skip_reason,
    target_hosts,
)
from netcontrol.routes.shared import _audit, _corr_id, _read_show_commands, _send_show_commands, caller_is_admin
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.state_captures")

router = APIRouter(prefix="/api/state-captures")

# Captures on demand at once (every server counted).
MAX_ACTIVE_CAPTURES = 5
CAPTURE_NOT_FOUND = "State capture not found"

BEFORE, AFTER = "before", "after"


class StateCaptureCreate(BaseModel):
    """``host_ids`` or ``group_id``."""

    name: str = Field(default="", max_length=100)
    host_ids: list[int] = Field(default_factory=list, max_length=MAX_HOSTS)
    group_id: int | None = None
    credential_id: int | None = None


def _read_plan(
    device_type: str | None, areas: Iterable[str] = ALL_AREAS
) -> tuple[tuple[str, ...], Callable[[dict[str, tuple[str, str]]], tuple[str, ...]]]:
    """The commands to send first and the function naming the ones to send
    after them from the first answers: only what the driver's allow list
    passes. The one place a capture's commands are chosen; ``areas`` are the
    ones it reads."""
    allowed = get_driver(device_type).show_commands
    areas = tuple(areas)

    def then(outputs: dict[str, tuple[str, str]]) -> tuple[str, ...]:
        if "routes" not in areas:
            return ()
        return tuple(command for command in route_commands(device_type, outputs) if allowed.allows(command))

    return tuple(command for command in first_commands(device_type, areas) if allowed.allows(command)), then


def read_on_session(conn: Any, device_type: str | None) -> dict[str, tuple[str, str]]:
    """Blocking: send a capture's commands on a session the caller already
    holds (no login, no disconnect) and return ``{command: (output, error
    type)}``. Run it with ``asyncio.to_thread``."""
    commands, then = _read_plan(device_type)
    return _send_show_commands(conn, commands, read_timeout=READ_TIMEOUT_SECONDS, then=then)


def _outcome(state: dict[str, Any]) -> tuple[str, str]:
    read = {area["status"] for area in state.values()}
    if "ok" not in read:
        return "failed", "Nothing could be read from the device's answers"
    return ("partial" if "failed" in read else "success"), ""


async def _read_host(host: dict, credential: dict, areas: Iterable[str] = ALL_AREAS) -> tuple[str, str, dict[str, Any]]:
    """One host's status, error and state of ``areas`` (empty when no session
    opened)."""
    device_type = host.get("device_type")
    commands, then = _read_plan(device_type, areas)

    try:
        outputs = await run_long_blocking(
            "ssh",
            _read_show_commands,
            host,
            credential,
            commands,
            read_timeout=READ_TIMEOUT_SECONDS,
            then=then,
            # The commands are the inventory type's: no other is tried.
            autodetect=False,
            enable_optional=True,
        )
        state = await asyncio.to_thread(parse_state, device_type, outputs, areas)
    except Exception as exc:  # noqa: BLE001 - one device must not end the capture
        LOGGER.warning("state capture: host %s not read: %s", host.get("id"), type(exc).__name__)
        return "failed", failure_text(exc), {}
    status, error = _outcome(state)
    return status, error, state


async def _heartbeat(capture_id: int) -> None:
    while True:
        await asyncio.sleep(db.COMMAND_RUN_HEARTBEAT_SECONDS)
        try:
            await db.touch_state_capture(capture_id)
        except Exception as exc:  # noqa: BLE001 - the next beat tries again
            LOGGER.warning("state capture %s: heartbeat failed: %s", capture_id, type(exc).__name__)


async def execute_capture(
    capture_id: int, work: list[tuple[int, dict]], credential: dict, areas: Iterable[str] = ALL_AREAS
) -> str:
    """Read the ``areas`` of every host of a capture (``(capture host id,
    host)``), as many at once as devices are worked on
    (``device_op_semaphore``), store each as it ends, then close the capture."""
    gate = app_state.device_op_semaphore()

    async def one(row_id: int, host: dict) -> None:
        async with gate:
            try:
                status, error, state = await _read_host(host, credential, areas)
                await db.finish_state_capture_host(row_id, status, error, summarise(state), state)
            except Exception as exc:  # noqa: BLE001 - finish_state_capture closes the host as failed
                LOGGER.warning(
                    "state capture %s: host %s not stored: %s", capture_id, host.get("id"), type(exc).__name__
                )

    beat = asyncio.ensure_future(_heartbeat(capture_id))
    try:
        await asyncio.gather(*(one(*item) for item in work))
    finally:
        beat.cancel()
    return await db.finish_state_capture(capture_id)


def _with_skip(host: dict, credential: dict, *, deferred: bool, areas: Iterable[str] = ALL_AREAS) -> dict:
    commands = list(first_commands(host.get("device_type"), areas))
    return {**host, "skip": skip_reason(host, commands, credential, deferred=deferred)}


async def capture_for_deployment(
    deployment_id: int, phase: str, host_ids: list[int], credential: dict, user: str, *, deferred: bool
) -> dict[int, dict]:
    """Take and store a deployment's capture ``before`` or ``after`` its
    change, and return it per host id (``status``, ``error``, ``state``).
    The hosts are read again from the inventory, and the address rule is
    applied to what is stored now: time has passed since the run started."""
    hosts = [
        _with_skip(h, credential, deferred=deferred, areas=BASE_AREAS) for h in await db.get_hosts_by_ids(host_ids)
    ]
    capture_id, rows = await db.create_state_capture(
        name="", group_id=None, created_by=user, hosts=hosts, deployment_id=deployment_id, phase=phase
    )
    login = {**credential, "secret": credential.get("secret") or ""}
    await execute_capture(capture_id, [(rows[int(h["id"])], h) for h in hosts if not h["skip"]], login, BASE_AREAS)
    return {int(row["host_id"]): row for row in await db.get_state_capture_states(capture_id)}


async def capture_for_upgrade(
    upgrade_device_id: int,
    phase: str,
    conn: Any,
    device_type: str | None,
    host_row: dict,
    *,
    user: str = "",
    config_backup_id: int | None = None,
) -> dict[str, Any]:
    """Take and store an upgrade device's capture ``before`` or ``after`` its
    reload on the session ``conn`` the caller holds (``read_on_session``: no
    second login). ``host_row`` is the inventory row, or one with no ``id``
    for a device added by address only; ``config_backup_id`` the backup taken
    on the same session (``None``: none, as for a device not in the
    inventory). Returns ``status``, ``error`` and ``state``; a read that
    fails is stored as failed, not raised."""
    host = {**host_row, "device_type": device_type or host_row.get("device_type"), "config_backup_id": config_backup_id}
    capture_id, rows = await db.create_state_capture(
        name="", group_id=None, created_by=user, hosts=[host], upgrade_device_id=upgrade_device_id, phase=phase
    )
    row_id = next(iter(rows.values()))
    state: dict[str, Any] = {}
    try:
        outputs = await asyncio.to_thread(read_on_session, conn, device_type)
        state = await asyncio.to_thread(parse_state, device_type, outputs)
        status, error = _outcome(state)
    except Exception as exc:  # noqa: BLE001 - a failed read must not stop the upgrade
        LOGGER.warning("state capture: upgrade device %s not read: %s", upgrade_device_id, type(exc).__name__)
        status, error = "failed", failure_text(exc)
    await db.finish_state_capture_host(row_id, status, error, summarise(state), state)
    await db.finish_state_capture(capture_id)
    return {"capture_id": capture_id, "status": status, "error": error, "state": state}


def compare_hosts(before: list[dict], after: list[dict]) -> list[dict[str, Any]]:
    """The hosts in both captures (``get_state_capture_states``) with what
    differs on each: ``areas`` (``device_state.compare_states``), and the
    ``error`` of a capture that did not read the host."""
    later = {row["host_id"]: row for row in after}
    return [
        {
            "host_id": row["host_id"],
            "hostname": later[row["host_id"]]["hostname"] or row["hostname"],
            "before_error": row["error"],
            "after_error": later[row["host_id"]]["error"],
            "areas": compare_states(row["state"], later[row["host_id"]]["state"]),
        }
        for row in before
        if row["host_id"] in later
    ]


async def _reader(request: Request) -> dict[str, Any]:
    """What the caller may read: the query arguments of a capture."""
    group_ids = await readable_groups(request)
    if await caller_is_admin(request):
        return {"group_ids": group_ids, "deployments_of": None}
    return {"group_ids": group_ids, "deployments_of": "" if group_ids is not None else caller_name(request)}


@router.get("")
@scoped("list")
async def list_captures(
    request: Request, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)
) -> list[dict]:
    """Newest first, counting only the devices the caller may read."""
    captures = await db.list_state_captures(limit=limit, offset=offset, **await _reader(request))
    return [await _named(request, capture) for capture in captures]


async def _named(request: Request, capture: dict) -> dict:
    """``capture`` without the name of a group the caller may not read."""
    group_id = capture.get("group_id")
    if group_id is not None and not (await request_scope(request)).can_read_group(group_id):
        capture["group_id"] = capture["group_name"] = None
    return capture


@router.post("", status_code=202)
@scoped("hosts")
async def start_capture(body: StateCaptureCreate, request: Request) -> dict:
    """Start a capture and answer its id; it goes on after the answer."""
    hosts = await target_hosts(request, host_ids=body.host_ids, group_id=body.group_id)
    credential, deferred = await sign_in(request, body.credential_id)
    rows = [_with_skip(host, credential, deferred=deferred) for host in hosts]
    runnable = [host for host in rows if not host["skip"]]
    if not runnable:
        raise HTTPException(400, f"No device left to read: {rows[0]['skip']}")
    if await db.count_active_state_captures() >= MAX_ACTIVE_CAPTURES:
        raise HTTPException(429, "Too many state captures are in progress; try again when one has finished")

    user = caller_name(request)
    capture_id, row_ids = await db.create_state_capture(
        name=body.name.strip(), group_id=body.group_id, created_by=user, hosts=rows
    )
    await _audit(
        "deployments",
        "state_capture.start",
        user=user,
        detail=f"id={capture_id} hosts={len(runnable)} skipped={len(rows) - len(runnable)}",
        correlation_id=_corr_id(request),
    )
    login = {**credential, "secret": credential.get("secret") or ""}
    work = [(row_ids[int(h["id"])], h) for h in runnable]
    supervise_task(
        asyncio.ensure_future(execute_capture(capture_id, work, login)),
        f"state capture {capture_id}",
    )
    return {"id": capture_id, "status": "running", "hosts": len(runnable), "skipped": len(rows) - len(runnable)}


async def _require_capture(request: Request, capture_id: int) -> dict:
    capture = await db.get_state_capture(capture_id, **await _reader(request))
    if capture is None:
        raise HTTPException(404, CAPTURE_NOT_FOUND)
    return await _named(request, capture)


@router.get("/{capture_id}")
@scoped("capture")
async def get_capture(capture_id: int, request: Request) -> dict:
    """A capture and, per device, what was read: status and count per area."""
    return await _require_capture(request, capture_id)


@router.get("/{capture_id}/hosts/{host_id}")
@scoped("capture")
async def get_capture_host(capture_id: int, host_id: int, request: Request) -> dict:
    """The whole state of one inventory device in a capture."""
    await _require_capture(request, capture_id)
    states = await db.get_state_capture_states(capture_id, group_ids=await readable_groups(request))
    found = next((row for row in states if row["host_id"] == host_id), None)
    if found is None:
        raise HTTPException(404, RUN_HOST_NOT_FOUND)
    return found


@router.get("/{capture_id}/compare/{other_id}")
@scoped("capture")
async def compare_captures(capture_id: int, other_id: int, request: Request) -> dict:
    """What differs from capture ``capture_id`` to ``other_id`` on the
    devices in both."""
    before, after = await _require_capture(request, capture_id), await _require_capture(request, other_id)
    readable = await readable_groups(request)
    hosts = await asyncio.to_thread(
        compare_hosts,
        await db.get_state_capture_states(capture_id, group_ids=readable),
        await db.get_state_capture_states(other_id, group_ids=readable),
    )
    for capture in (before, after):
        capture.pop("hosts")
    return {"before": before, "after": after, "hosts": hosts}
