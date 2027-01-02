"""
jobs.py -- Job orchestration routes: launch, cancel, retry, priority, queue, WebSocket streaming.

Object scope: a job is visible (lists, queue, detail, events, live stream)
to an account limited to selected inventory groups only when every target
is readable (``job_visible``); launching, cancelling and re-running need
every target writable, and ad-hoc addresses (outside the inventory) are
refused for such accounts.

Output: a job's log holds what the devices answered, configuration lines
included. It is stored as written and returned as written to an admin, the
API token, or a holder of ``config-backups.write`` who may change every
target (the rule of ``config_visibility``); every other reader gets it with
the configuration secrets masked (``_reads_raw_output``).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from routes.runner import (
    STATUS_PARTIAL,
    STATUS_SUCCESS,
    LogEvent,
    PlaybookResult,
    execute_playbook,
    get_playbook_class,
)
from routes.secret_resolver import (
    SecretResolutionError,
    SecretScrubber,
    extract_secret_names,
    has_secret_references,
    redact_secrets_in_text,
    resolve_secret_bodies,
    resolve_secrets,
)

import netcontrol.routes.state as state
from netcontrol import job_inputs, job_schedule_guard, remote_jobs
from netcontrol.account_rules import API_TOKEN_USER
from netcontrol.ansible_device_types import inventory_hosts_by_key
from netcontrol.approvals import ApprovalDecision, decision_audit_detail, require_different_approver
from netcontrol.dynamic_groups import resolve_group, scope_for_launcher
from netcontrol.managed_targets import (
    ADDRESS_AWAITING_CONFIRMATION,
    ADDRESS_NOT_SET_BY_OWNER,
    address_confirmed,
    credential_is_shared,
    may_send_credential,
    name_hosts,
    split_by_confirmation,
    unmanaged_addresses,
)
from netcontrol.mcp.redact import StreamRedactor, redact_log_events
from netcontrol.object_scope import (
    READ_ONLY_DETAIL,
    ObjectScope,
    refuse_scoped,
    request_scope,
    require_group,
    require_host_ids,
    scope_for_user,
    scoped,
    ws_scope,
)
from netcontrol.routes.auth import _get_user_features
from netcontrol.routes.config_visibility import RAW_CONFIG_FEATURE, has_raw_config_feature
from netcontrol.routes.host_identity import host_ip_problem
from netcontrol.routes.playbooks import (
    checked_environment_id,
    effective_input_schema,
    playbook_permissions,
    playbook_supports_dry_run,
)
from netcontrol.routes.shared import (
    LIVE_STREAMS,
    _audit,
    _corr_id,
    _get_session,
    caller_features,
    caller_is_admin,
    credential_session,
    device_login,
    limit_websocket,
    require_credential_access,
    require_owner_or_admin,
    supervise_task,
    unattended_refusal,
    verify_ws_session,
)
from netcontrol.schedule_wake import WORKFLOW_ENGINE_WAKE
from netcontrol.telemetry import configure_logging

# Grace period (seconds) after a live job before re-probing SNMP on affected
# hosts.  Some devices briefly restart their SNMP agent when config changes
# are written, so polling too early would produce transient failures.
_POST_JOB_REPROBE_DELAY = 15

try:
    from routes.ansible_runner_backend import execute_ansible_playbook

    ANSIBLE_RUNNER_AVAILABLE = True
except ImportError:
    ANSIBLE_RUNNER_AVAILABLE = False

LOGGER = configure_logging("plexus.jobs")

router = APIRouter()
# Approve and deny: gated by jobs.approve in the handler, which is granted on
# its own (not with jobs.write), so mounted with the plain jobs feature.
approvals_router = APIRouter()
ws_router = APIRouter()  # WebSocket routes - registered without HTTP auth dependency

# ── Module-level state ────────────────────────────────────────────────────────

_MAX_CONCURRENT_JOBS = int(__import__("os").getenv("APP_MAX_CONCURRENT_JOBS", "4"))
_job_semaphore = asyncio.Semaphore(_MAX_CONCURRENT_JOBS)

# Active WebSocket connections keyed by job_id
_job_sockets: dict[int, list[WebSocket]] = {}
_job_sockets_lock = asyncio.Lock()
# One per job that has written output, from its first line to its end: the
# masked form of the live stream, for viewers who do not read it as written.
_job_output_maskers: dict[int, StreamRedactor] = {}

# Cap for the history replay a WS client gets on connect; the full log is
# available via GET /api/jobs/{id}/events (limit up to 100k).
_WS_HISTORY_REPLAY_LIMIT = 2000

# The recent log of each job this process has taken from the queue, from the
# moment it is picked until its stream ends: seeded with the stored lines
# (rows with an ``id``), then every line broadcast for it (no ``id``; the
# runner stores its lines in batches after broadcasting them). A viewer that
# connects to such a job replays this instead of the database, under the
# same lock the broadcast uses, so no line falls between replay and live.
_job_live_backlogs: dict[int, deque[dict]] = {}

# A job in one of these states has not finished: it is waiting for a worker
# slot (queued) or executing (running). Anything else is terminal.
_ACTIVE_JOB_STATUSES = ("queued", "running")
# A job whose playbook needs approval waits in pending_approval (the queue
# never starts it) until it is approved (-> queued) or denied (-> denied,
# terminal). It can be cancelled while it waits.
_CANCELLABLE_JOB_STATUSES = (db.JOB_PENDING_APPROVAL, *_ACTIVE_JOB_STATUSES)
# A viewer of a job in one of these states stays subscribed: it has not
# finished yet (a pending job may still be approved and run).
_LIVE_JOB_STATUSES = _CANCELLABLE_JOB_STATUSES
# The feature key that lets a user approve or deny jobs (admins always may).
JOB_APPROVE_FEATURE = "jobs.approve"
# The log line of a cancelled job: written by its runner, or by the cancel
# itself for a job that has none (awaiting approval, queued).
_JOB_CANCELLED_LINE = "Job cancelled by user"
# How long a cancel waits for the job's runner to log the cancellation and
# end the stream, so that viewers get that line before job_complete.
_CANCEL_WIND_DOWN_SECONDS = 5.0


def _reads_raw(ws: WebSocket) -> bool:
    """Whether a subscriber gets job output as written. ``websocket_job``
    says so on the socket; one that says nothing gets it masked."""
    return getattr(getattr(ws, "state", None), "raw_job_output", False) is True


async def _broadcast_to_job_sockets(job_id: int, payload: dict) -> None:
    """Send one payload to every subscriber of a job, concurrently.

    The payload is serialized once (N viewers used to cost N identical
    json encodes) and sends run in parallel, so a slow client only delays
    itself - bounded by the per-socket timeout - instead of holding up the
    other subscribers and the job's event loop. Dead sockets are pruned.

    A log line (a payload with no ``type``) is serialized a second time,
    masked, for the subscribers who do not read output as written. Every
    line passes the job's masker, viewers or not, so it knows a key block is
    open when a later line is masked.

    A log line joins the job's live backlog in the same critical section
    that reads the subscriber list, so a viewer subscribing at the same time
    gets it either in its replay or live, never both and never neither. A
    ``job_complete`` frame is the last of a stream: it takes the subscriber
    list and the backlog away in that section too, so no viewer can
    subscribe after it was sent and before the stream ends.
    """
    async with _job_sockets_lock:
        if payload.get("type") == "job_complete":
            sockets = _job_sockets.pop(job_id, [])
            _job_live_backlogs.pop(job_id, None)
        else:
            sockets = list(_job_sockets.get(job_id, []))
            backlog = _job_live_backlogs.get(job_id) if "type" not in payload else None
            if backlog is not None:
                backlog.append(payload)
    message = payload.get("message") if "type" not in payload else None
    masker = _job_output_maskers.setdefault(job_id, StreamRedactor()) if isinstance(message, str) else None
    source = str(payload.get("host") or "")
    if not sockets:
        if masker is not None:
            masker.advance(source, message)
        return
    text = json.dumps(payload)
    masked_text = text
    if masker is not None:
        if all(_reads_raw(ws) for ws in sockets):
            masker.advance(source, message)
        else:
            masked = masker.mask(source, message)
            if masked != message:
                masked_text = json.dumps({**payload, "message": masked})

    async def _send(ws: WebSocket) -> WebSocket | None:
        return None if await _deliver(ws, text if _reads_raw(ws) else masked_text) else ws

    results = await asyncio.gather(*(_send(ws) for ws in sockets))
    dead = [ws for ws in results if ws is not None]
    if dead:
        async with _job_sockets_lock:
            for ws in dead:
                try:
                    _job_sockets[job_id].remove(ws)
                except (ValueError, KeyError) as exc:
                    LOGGER.debug("job %s: dead WS already removed: %s", job_id, exc)


async def _deliver(ws: WebSocket, text: str) -> bool:
    """Send one serialized frame to a subscriber; False when it is gone.

    A subscriber still sending its replay holds the frame in its pending
    list instead (``websocket_job`` sends those after the replay). The
    check and the append have no await between them, so a frame is either
    held before the replay ends or sent after it.
    """
    pending = _replay_pending(ws)
    if pending is not None:
        pending.append(text)
        return True
    try:
        await asyncio.wait_for(ws.send_text(text), timeout=5)
        return True
    except Exception:
        return False


def _replay_pending(ws: WebSocket) -> list[str] | None:
    """The frames held for a subscriber that is still replaying, else None."""
    return getattr(getattr(ws, "state", None), "job_replay_pending", None)


def _subscribe_replaying(job_id: int, ws: WebSocket) -> None:
    """Add a subscriber whose live frames wait until its replay is sent.
    Call with ``_job_sockets_lock`` held."""
    ws.state.job_replay_pending = []
    _job_sockets.setdefault(job_id, []).append(ws)


async def _unsubscribe(job_id: int, ws: WebSocket) -> None:
    """Remove a subscriber; a job left with none is forgotten."""
    async with _job_sockets_lock:
        sockets = _job_sockets.get(job_id)
        if sockets is not None and ws in sockets:
            sockets.remove(ws)
            if not sockets:
                del _job_sockets[job_id]


async def _flush_replay(ws: WebSocket) -> None:
    """Send the frames held while a subscriber replayed, in order, then
    stream to it directly. Frames held during a send join the same list and
    go out in this loop; the list is found empty and dropped with no await
    in between, so no frame is left behind."""
    pending = _replay_pending(ws)
    while pending:
        await ws.send_text(pending.pop(0))
    ws.state.job_replay_pending = None


async def _open_job_backlog(job_id: int) -> None:
    """Start the live backlog of a job the queue has picked, seeded with its
    stored lines. Called before any line of the job is emitted."""
    seed = await db.get_job_events(job_id, limit=_WS_HISTORY_REPLAY_LIMIT)
    async with _job_sockets_lock:
        _job_live_backlogs[job_id] = deque(seed, maxlen=_WS_HISTORY_REPLAY_LIMIT)


async def _drop_job_backlog(job_id: int) -> None:
    """Forget the backlog of a job that stays live but this process does not
    run now; its subscribers stay, and the next pick seeds a new backlog."""
    async with _job_sockets_lock:
        _job_live_backlogs.pop(job_id, None)


async def _end_job_stream(job_id: int) -> list[WebSocket]:
    """Forget a finished job's subscribers, masker and backlog; the
    subscribers it had."""
    async with _job_sockets_lock:
        _job_output_maskers.pop(job_id, None)
        _job_live_backlogs.pop(job_id, None)
        return _job_sockets.pop(job_id, [])


async def _emit_job_event(job_id: int, level: str, message: str, host: str = "") -> None:
    """Store one log line of a job that has not finished and stream it to
    its viewers."""
    await db.add_job_event(job_id, level, message, host)
    await _broadcast_to_job_sockets(job_id, LogEvent(level, message, host).to_dict())


async def _complete_job_stream(job_id: int, status: str) -> None:
    """Tell a job's viewers how it ended and end its stream."""
    await _broadcast_to_job_sockets(job_id, {"type": "job_complete", "job_id": job_id, "status": status})
    await _end_job_stream(job_id)
    # A step of a workflow run may wait for this job: the engine looks now.
    WORKFLOW_ENGINE_WAKE.wake()


async def _fail_queued_job(job_id: int, message: str, *, only_from: tuple[str, ...] = ("queued",)) -> None:
    """Fail a job before it started: log why, mark it failed and end its
    stream. The line is stored before the status changes, so a viewer that
    sees the job finished finds the reason in the stored log.

    Only a job still in ``only_from`` is failed: one cancelled while the
    queue was preparing it stays cancelled, and its stream ends with that
    status. The job's ``end_reason`` says whether it was still queued
    (``not_started``) or already marked running (``interrupted``)."""
    await _emit_job_event(job_id, "error", message)
    if await db.finish_job(job_id, status="failed", only_from=only_from, before_its_run=True):
        await _complete_job_stream(job_id, "failed")
    else:
        LOGGER.info("Queue: job %d was no longer %s when it failed; its status is kept", job_id, " or ".join(only_from))
        await _release_unstarted_job_stream(job_id)


# What a launch is refused with when its group has no host now (a schedule
# skips that start instead of pausing: ``netcontrol.job_schedule_dispatch``).
NO_GROUP_HOSTS = "No hosts in inventory group"
NO_DYNAMIC_GROUP_HOSTS = "The dynamic group matches no hosts"

_running_job_tasks: dict[int, asyncio.Task] = {}  # job_id -> asyncio.Task for cancellation
_running_tasks_lock = asyncio.Lock()

# Set at shutdown so the queue processor stops launching new jobs while
# in-flight ones drain (see drain_running_jobs).
_shutting_down = False

_PRIORITY_LABELS = {0: "low", 1: "below-normal", 2: "normal", 3: "high", 4: "critical"}
_JOB_EVENT_BATCH_SIZE = max(1, int(os.getenv("APP_JOB_EVENT_BATCH_SIZE", "50")))
_JOB_EVENT_FLUSH_SECONDS = max(0.01, float(os.getenv("APP_JOB_EVENT_FLUSH_SECONDS", "0.1")))


def _validate_ad_hoc_ip(ip_str: str) -> str:
    """Validate that an ad-hoc IP is a valid unicast address not in reserved ranges."""
    problem = host_ip_problem(ip_str)
    if problem == "invalid":
        raise HTTPException(400, f"Invalid IP address: {ip_str}")
    if problem:
        raise HTTPException(400, f"IP address {ip_str} is in a reserved range and cannot be targeted")
    return ip_str


def _template_lines(content: str) -> list[str]:
    """Parse a template body into runnable command lines.

    Strips blank lines and ``#`` comments.  Factored out so the flat
    body and every per-device_type variant are parsed identically (the
    three former copies of this comprehension could drift).
    """
    return [line.rstrip() for line in (content or "").splitlines() if line.strip() and not line.strip().startswith("#")]


class _JobEventWriter:
    """Persist job events asynchronously in ordered batches."""

    _STOP = object()

    def __init__(
        self,
        job_id: int,
        *,
        batch_size: int = _JOB_EVENT_BATCH_SIZE,
        flush_seconds: float = _JOB_EVENT_FLUSH_SECONDS,
    ):
        self.job_id = job_id
        self.batch_size = max(1, batch_size)
        self.flush_seconds = max(0.01, flush_seconds)
        self.queue: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.task = asyncio.create_task(self._run())

    def enqueue(self, event: LogEvent) -> None:
        if self.closed:
            raise RuntimeError("job event writer is closed")
        if self.task.done():
            self.task.result()
        self.queue.put_nowait((event.level, event.message, event.host))

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.queue.put_nowait(self._STOP)
        await self.task

    async def _run(self) -> None:
        batch: list[tuple[str, str, str]] = []
        stopping = False
        while not stopping:
            item = await self.queue.get()
            if item is self._STOP:
                stopping = True
            else:
                batch.append(item)

            while not stopping and len(batch) < self.batch_size:
                try:
                    item = await asyncio.wait_for(self.queue.get(), timeout=self.flush_seconds)
                except TimeoutError:
                    break
                if item is self._STOP:
                    stopping = True
                else:
                    batch.append(item)

            if batch:
                try:
                    await db.add_job_events(self.job_id, batch)
                except Exception as exc:
                    # A transient write failure must not kill this task:
                    # enqueue() re-raises a dead writer's exception inside the
                    # playbook's event callback, aborting the live device job.
                    # Retry once, then drop the batch and keep the job alive.
                    LOGGER.warning(
                        "job %s: event batch write failed (%s); retrying once", self.job_id, type(exc).__name__
                    )
                    try:
                        await asyncio.sleep(0.5)
                        await db.add_job_events(self.job_id, batch)
                    except Exception as exc2:
                        LOGGER.error(
                            "job %s: dropping %d job event(s) after retry failed: %s",
                            self.job_id,
                            len(batch),
                            type(exc2).__name__,
                        )
                batch = []


class _JobOutputScrubber:
    """The one place a job's output is scrubbed of secret values before it
    is stored or streamed: one ``SecretScrubber`` per job, fed every event
    in order, so a value split across two events is masked too. ``flush``
    emits what it still holds when the job ends."""

    def __init__(self, job_id: int, secret_values: set[str] | None):
        self.job_id = job_id
        self._scrubber = SecretScrubber(secret_values) if secret_values else None
        self._last: LogEvent | None = None

    def scrub(self, event: LogEvent) -> LogEvent:
        if self._scrubber is None:
            return event
        self._last = event
        return LogEvent(
            level=event.level,
            message=self._scrubber.feed(event.message),
            host=event.host,
            timestamp=event.timestamp,
        )

    def scrub_complete(self, message: str) -> str:
        """Remote lines have already passed a streaming scrubber per attempt.

        Check against all the parent's values without joining unrelated hosts'
        tails or moving a fragment to another host.
        """
        return self._scrubber.scrub(message) if self._scrubber else message

    async def flush(self, event_writer: _JobEventWriter) -> None:
        if self._scrubber is None:
            return
        held = self._scrubber.flush()
        if not held:
            return
        last = self._last
        event = LogEvent(level=last.level if last else "info", message=held, host=last.host if last else "")
        if event_writer.closed:
            await db.add_job_event(self.job_id, event.level, event.message, event.host)
        else:
            event_writer.enqueue(event)
        await _broadcast_to_job_sockets(self.job_id, event.to_dict())


def _device_ids_by_name(hosts: list[dict], *, python_playbook: bool) -> dict[str, set[int]]:
    """Python events can share a hostname. An Ansible key names just one host."""
    by_name: dict[str, set[int]] = {}
    for host in hosts:
        if host.get("id") is None:
            continue
        address = str(host.get("ip_address") or "")
        host_id = int(host["id"])
        if address:
            by_name.setdefault(address, set()).add(host_id)
        if python_playbook and (hostname := host.get("hostname")):
            by_name.setdefault(hostname, set()).add(host_id)
            by_name.setdefault(f"{hostname}_{address}", set()).add(host_id)
    if not python_playbook:
        # Inventory keys take precedence over address aliases.
        for key, host in inventory_hosts_by_key(hosts).items():
            if key:
                by_name[key] = {int(host["id"])} if host.get("id") is not None else set()
    return by_name


def job_outputs(
    result: PlaybookResult, hosts: list[dict], secret_values: set[str] | None, *, python_playbook: bool = False
) -> tuple[dict, list[str]]:
    """What a finished job hands to a workflow (``jobs.outputs_json``) and
    the names of the values left out.

    ``values``: the task's declared outputs. One that holds a secret of this
    job (a secret variable, the credential's password or enable secret), in
    any form the log scrubber knows, is left out whole: a secret is not
    stored, shown or passed on, masked or not. ``devices_ok`` and
    ``devices_failed``: the ids of the devices that finished and that
    failed, present only when the run named its devices. A device in
    both lists counts as failed."""
    scrubber = SecretScrubber(secret_values) if secret_values else None
    values: dict = {}
    dropped: list[str] = []
    for name, value in (result.outputs or {}).items():
        text = value if isinstance(value, str) else json.dumps(value)
        if scrubber is not None and scrubber.scrub(text) != text:
            dropped.append(str(name))
            continue
        values[str(name)] = value
    outputs: dict = {"values": values}
    if result.ok_hosts is not None and result.failed_hosts is not None:
        by_name = _device_ids_by_name(hosts, python_playbook=python_playbook)
        ok = {host_id for name in result.ok_hosts for host_id in by_name.get(name, ())}
        failed = {host_id for name in result.failed_hosts for host_id in by_name.get(name, ())}
        outputs["devices_ok"] = sorted(ok - failed)
        outputs["devices_failed"] = sorted(failed)
    return outputs, dropped


async def _finish_with_outputs(
    job_id: int,
    result: PlaybookResult,
    hosts: list[dict],
    secret_values: set[str] | None,
    *,
    python_playbook: bool = False,
) -> str:
    """Store the result and workflow outputs. A recovered job stays failed."""
    outputs, dropped = job_outputs(result, hosts, secret_values, python_playbook=python_playbook)
    for name in dropped:
        await db.add_job_event(
            job_id, "warning", f"Output '{name}' was dropped: its value holds a secret, which is never passed on."
        )
    recorded = await db.finish_job(
        job_id,
        status=result.status,
        hosts_ok=result.hosts_ok,
        hosts_failed=result.hosts_failed,
        hosts_skipped=result.hosts_skipped,
        outputs=outputs,
        **({"end_reason": result.end_reason} if result.end_reason else {}),
    )
    return "failed" if recorded is False else result.status


# ── Pydantic Models ──────────────────────────────────────────────────────────


class JobLaunch(BaseModel):
    playbook_id: int
    run_from: remote_jobs.RunFrom | None = None
    ansible_environment_id: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    inventory_group_id: int | None = None  # Optional for backward compatibility
    host_ids: list[int] | None = None  # List of specific host IDs to target
    # Ordinary jobs resolve a dynamic group at queue start. A signed
    # destination review freezes the IDs and the queue rechecks access.
    dynamic_group_id: int | None = None
    ad_hoc_ips: list[str] | None = None  # Free-form IP addresses not in inventory
    credential_id: int | None = None
    template_id: int | None = None
    dry_run: bool = True
    priority: int = 2  # 0=low, 1=below-normal, 2=normal, 3=high, 4=critical
    depends_on: list[int] | None = None  # Job IDs that must complete before this runs
    parameters: dict | None = None  # Legacy name for ``inputs``
    # Values for the playbook's typed input schema (netcontrol/job_inputs.py).
    inputs: dict | None = None
    # True runs live (Ansible without --check). Wins over ``dry_run`` when
    # given; when neither says otherwise the job is a dry run.
    commit: bool | None = None

    # Forbid unknown fields for strict payload validation.
    model_config = ConfigDict(extra="forbid")


# ── Typed inputs and per-job permissions ────────────────────────────────────


def _input_error(exc: job_inputs.JobInputError) -> HTTPException:
    """422 with one message per field (the custom-fields wire contract)."""
    return HTTPException(status_code=422, detail={"message": exc.message, "fields": exc.fields})


def _coerce_parameters(schema: list[dict], raw: dict) -> dict:
    """Validate + coerce launch-time inputs against the playbook's schema.

    Returns the coerced dict (only keys declared in schema, properly typed).
    Raises HTTPException(422) with per-field messages so the operator sees
    every error before the job is queued.
    """
    if not schema:
        return {}
    try:
        return job_inputs.validate_inputs(job_inputs.normalize_schema(schema), raw)
    except job_inputs.JobInputError as exc:
        raise _input_error(exc)


_ANSIBLE_ADMIN_ONLY = "Ansible playbooks can be run by admins only"


def playbook_admin_only(playbook: dict) -> bool:
    """Ansible playbooks run arbitrary code on the controller: only admins
    launch, retry or re-run them."""
    return playbook.get("type") == "ansible"


async def _require_playbook_launch(request: Request, playbook: dict) -> None:
    """Refuse (403) a non-admin caller a playbook only admins may run. Used
    by launch, retry and rerun; the queue re-checks the launcher
    (``_launcher_may_run``) before the job starts."""
    if not playbook_admin_only(playbook):
        return
    try:
        await require_owner_or_admin(request, None)
    except HTTPException as exc:
        raise HTTPException(403, _ANSIBLE_ADMIN_ONLY) from exc


async def _launcher_is_admin(launched_by: str | None) -> bool:
    """Whether the launcher of a job is (still) an admin: an enabled admin
    account, or the server API token (admin-equivalent), whose jobs are
    stored under its reserved name, which no account holds. Fails closed on
    an unknown or disabled user, and on one of a sign-in that is not in use
    (``unattended_refusal``)."""
    user = await db.get_user_by_username(launched_by) if launched_by else None
    if user is None:
        return launched_by == API_TOKEN_USER
    return bool(not unattended_refusal(user) and user.get("role") == "admin")


async def _launcher_may_run(playbook: dict, launched_by: str | None) -> bool:
    """Whether the job's launcher may still run ``playbook`` when the queue
    starts it: the playbook may have become Ansible after launch, and the
    launcher may have lost the admin role. Fails closed on an unknown user."""
    if not playbook_admin_only(playbook):
        return True
    return await _launcher_is_admin(launched_by)


# ── Secret variables and ad-hoc targets ──────────────────────────────────────
#
# A job whose template or inputs use secret variables sends their values to
# every target. An ad-hoc address may be a device the launcher controls, so a
# non-admin may send secrets only to inventory hosts they may change (an
# ad-hoc address equal to such a host's IP counts as that host). Checked at
# launch, retry and rerun, and again when the queue starts the job.

# One message for a secret that does not exist and one the job may not use,
# so names cannot be probed.
SECRET_UNAVAILABLE = "The job references a secret variable that does not exist or that it may not use"
# A secret the job may use whose stored value the server's key cannot
# decrypt (saved under another key): saying so tells no more than the
# secret being usable, which the launcher knows already.
SECRET_UNREADABLE = (
    "A secret variable the job uses cannot be decrypted: the server's encryption key changed since it "
    "was saved. Re-enter its value under Credentials → Secret Variables"
)


def _secret_failure(exc: SecretResolutionError, unavailable: str) -> str:
    """The job log line for ``exc``: ``unavailable`` unless every secret it
    names is only undecryptable."""
    return f"{SECRET_UNREADABLE}." if exc.unreadable and exc.unreadable == exc.missing else unavailable


def _secrets_need_inventory(addresses: list[str]) -> str:
    shown = ", ".join(addresses[:5]) + (", ..." if len(addresses) > 5 else "")
    return (
        "This job uses secret variables, so it may target only inventory hosts you can change "
        "whose address an admin confirmed; "
        f"the address(es) {shown} are not, and only an admin may send secrets to them"
    )


async def _template_command_lines(template_id: int | None) -> list[str]:
    """Every command line of a template and of its per-device-type variants
    (a variant can reference its own secrets)."""
    if not template_id:
        return []
    tpl = await db.get_template(template_id)
    if not tpl:
        return []
    lines = _template_lines(tpl["content"])
    for variant in await db.get_template_variants(tpl["name"]):
        lines += _template_lines(variant["content"])
    return lines


def _params_use_secrets(params: dict) -> bool:
    """Whether stored job inputs hold ``{{secret.NAME}}`` references."""
    return any(isinstance(value, str) and has_secret_references(value) for value in params.values())


def _secret_inputs_given(schema: list[dict], values: dict) -> bool:
    """Whether launch-time ``values`` fill a ``secret`` field of ``schema``."""
    if not schema or not values:
        return False
    return any(f.get("type") == "secret" and f.get("name") in values for f in job_inputs.normalize_schema(schema))


async def _stored_job_secret_lines(job: dict) -> list[str]:
    """A stored job's template lines (every variant) and its input values
    that hold ``{{secret.NAME}}`` references (retry and rerun run it again
    as stored)."""
    lines = await _template_command_lines(job.get("template_id"))
    params = _stored_params(job.get("parameters"))
    return lines + [v for v in params.values() if isinstance(v, str) and has_secret_references(v)]


async def _require_secret_use(lines: list[str], caller: tuple[str, list[int]]) -> None:
    """400 (``SECRET_UNAVAILABLE``) when ``lines`` reference a secret variable
    that does not exist or whose ``usable_by`` rule does not allow ``caller``
    (role, access group ids): the two read the same. Checked without
    decrypting anything; the queue checks the launcher again."""
    if not lines or not has_secret_references("\n".join(lines)):
        return
    try:
        await resolve_secrets(lines, redact=True, user=caller)
    except SecretResolutionError as exc:
        # Server log only: the names stay out of the response.
        LOGGER.info("job request: unavailable secret variable(s): %s", ", ".join(exc.missing))
        raise HTTPException(
            400, f"{SECRET_UNAVAILABLE}. Check the template against Credentials → Secret Variables."
        ) from None


async def _require_secret_targets(request: Request, ad_hoc_ips: list[str] | None, *, uses_secrets: bool) -> None:
    """403 when a non-admin caller would send secret variables to an ad-hoc
    address that is not an inventory host they may change. Checked before
    any secret is looked up, so the answer is the same whether it exists."""
    if not uses_secrets or not ad_hoc_ips or await caller_is_admin(request):
        return
    outside = await unmanaged_addresses(ad_hoc_ips, request)
    if outside:
        raise HTTPException(403, _secrets_need_inventory(outside))


async def _require_stored_secrets(request: Request, job: dict) -> None:
    """Retry and rerun (Run Live) of a stored job: the ad-hoc target check
    of ``_require_secret_targets``, then, for a non-admin caller, every
    secret the job references must exist and allow them (``_require_secret_use``,
    the launch refusal). Admins and API token callers keep the old answer: a
    missing secret fails the new job when the queue starts it."""
    lines = await _stored_job_secret_lines(job)
    uses_secrets = bool(lines) and has_secret_references("\n".join(lines))
    await _require_secret_targets(request, _stored_list(job, "ad_hoc_ips"), uses_secrets=uses_secrets)
    if not uses_secrets:
        return
    caller = await job_inputs.user_permissions(_get_session(request))
    if caller[0] != "admin":
        await _require_secret_use(lines, caller)


async def _launcher_secret_targets_refused(job: dict, hosts: Iterable[dict] = ()) -> list[str]:
    """Queue-time recheck of ``_require_secret_targets`` against the job's
    launcher: the addresses that launcher may not send secrets to (empty:
    none), the ad-hoc ones and those of the job's inventory ``hosts`` whose
    address awaits an admin's confirmation (``managed_targets``). The
    caller has established the job uses secrets."""
    ad_hoc = [str(ip) for ip in (_stored_list(job, "ad_hoc_ips") or [])]
    awaiting = [
        str(h.get("ip_address") or h.get("hostname") or h.get("id"))
        for h in hosts
        if h.get("id") is not None and not address_confirmed(h)
    ]
    launched_by = job.get("launched_by")
    if not (ad_hoc or awaiting) or await _launcher_is_admin(launched_by):
        return []
    refused = await unmanaged_addresses(ad_hoc, await scope_for_launcher(launched_by)) if ad_hoc else []
    return refused + awaiting


async def _require_job_permission(request: Request, playbook: dict, *, commit: bool) -> None:
    """Refuse (403) a caller the playbook's run - or, for a live run, commit -
    rule does not allow. Admins and API token callers always pass."""
    role, group_ids = await job_inputs.user_permissions(_get_session(request))
    permissions = playbook_permissions(playbook)
    if not job_inputs.is_allowed(permissions, "run", role=role, group_ids=group_ids):
        raise HTTPException(403, f"You are not allowed to run '{playbook['name']}'")
    if commit and not job_inputs.is_allowed(permissions, "commit", role=role, group_ids=group_ids):
        raise HTTPException(
            403, f"You may run '{playbook['name']}' as a dry run only; committing changes is not allowed"
        )


def _stored_params(raw: object) -> dict:
    """A job row's ``parameters`` JSON as a dict (``{}`` if absent or bad)."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            value = json.loads(raw)
        except TypeError, ValueError:
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def _stored_list(job: dict, column: str) -> list | None:
    """A job row's JSON list column (``host_ids``, ``ad_hoc_ips``) or ``None``."""
    raw = job.get(column)
    if not raw:
        return None
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError) as exc:
        LOGGER.warning("job %s: failed to parse %s: %s", job.get("id"), column, exc)
        return None
    return value if isinstance(value, list) else None


def job_clone_spec(job: dict) -> dict:
    """What a new job needs to run ``job`` again: playbook, targets,
    credential, template, priority and inputs (no mode, no launcher).
    Used by retry, rerun and the ChatOps job presets."""
    return {
        "playbook_id": job["playbook_id"],
        "ansible_environment_id": job.get("ansible_environment_id"),
        "inventory_group_id": job.get("inventory_group_id"),
        "credential_id": job.get("credential_id"),
        "template_id": job.get("template_id"),
        "priority": job.get("priority", 2),
        "host_ids": _stored_list(job, "host_ids"),
        "ad_hoc_ips": _stored_list(job, "ad_hoc_ips"),
        "parameters": _stored_params(job.get("parameters")) or None,
        "dynamic_group_id": job.get("dynamic_group_id"),
    }


def playbook_requires_approval(playbook: dict | None) -> bool:
    """Whether jobs launched from ``playbook`` wait for approval."""
    return bool(playbook and playbook.get("approval_required"))


def launch_status(approval_required: bool) -> str:
    """The status a newly launched job starts in."""
    return db.JOB_PENDING_APPROVAL if approval_required else "queued"


async def queue_job_from_spec(
    spec: dict, *, dry_run: bool, launched_by: str, approval_required: bool | None = None
) -> int:
    """Queue a job from a ``job_clone_spec`` and kick the queue. The caller
    has already checked the launcher may run it. A job whose playbook needs
    approval (``approval_required``; ``None``: read from the playbook) is
    stored as ``pending_approval`` instead and the queue is not kicked."""
    if approval_required is None:
        approval_required = playbook_requires_approval(await db.get_playbook(int(spec["playbook_id"])))
    new_job_id = await db.create_job(
        spec["playbook_id"],
        spec.get("inventory_group_id"),
        spec.get("credential_id"),
        spec.get("template_id"),
        dry_run,
        launched_by=launched_by,
        priority=spec.get("priority", 2),
        host_ids=spec.get("host_ids"),
        ad_hoc_ips=spec.get("ad_hoc_ips"),
        parameters=spec.get("parameters"),
        ansible_environment_id=spec.get("ansible_environment_id"),
        dynamic_group_id=spec.get("dynamic_group_id"),
        approval_required=approval_required,
    )
    if not approval_required:
        supervise_task(asyncio.ensure_future(_process_job_queue()), "job queue")
    return new_job_id


# ── Object scope ─────────────────────────────────────────────────────────────

_JOB_NOT_FOUND = "Job not found"


async def job_visible(scope: ObjectScope, job: dict, username: str | None, *, write: bool = False) -> bool:
    """Whether a caller with ``scope`` (signed in as ``username``) may see
    ``job`` (``write``: cancel or re-run it): every target must be readable
    (writable). No ad-hoc addresses (they are outside the inventory); the
    stored host selection all in the caller's groups (an unknown host
    fails); a dynamic group job only for its launcher (it resolves within the
    launcher's own scope); else the job's inventory group. The SQL form of
    this rule is ``routes.db.jobs.job_scope_condition``."""
    return await targets_visible(scope, job, write=write, dynamic=bool(username) and job.get("launched_by") == username)


async def targets_visible(scope: ObjectScope, spec: dict, *, write: bool = False, dynamic: bool) -> bool:
    """The target rule of ``job_visible`` for any record with a job's target
    columns (``ad_hoc_ips``, ``host_ids``, ``dynamic_group_id``,
    ``inventory_group_id``): a job, or a saved job. ``dynamic``: the answer
    for a dynamic group target, which each record decides its own way."""
    if scope.unrestricted:
        return True
    if _stored_list(spec, "ad_hoc_ips"):
        return False
    allowed = scope.can_write_group if write else scope.can_read_group
    host_ids = _stored_list(spec, "host_ids")
    if host_ids:
        try:
            ids = list(dict.fromkeys(int(h) for h in host_ids))
        except TypeError, ValueError:
            return False
        hosts = await db.get_hosts_by_ids(ids)
        return len(hosts) == len(ids) and all(allowed(h.get("group_id")) for h in hosts)
    if spec.get("dynamic_group_id"):
        return dynamic
    group_id = spec.get("inventory_group_id")
    return group_id is not None and allowed(group_id)


async def _reads_raw_output(has_feature: bool, scope: ObjectScope, job: dict, username: str | None) -> bool:
    """Whether a reader of ``job`` gets its output as written: the feature
    that reads device configuration with its secrets (``has_feature``) and
    the right to change every target of the job."""
    return has_feature and await job_visible(scope, job, username, write=True)


def _caller_name(request: Request) -> str:
    session = _get_session(request)
    return session["user"] if session else ""


async def _job_list_filter(request: Request) -> dict:
    """Keyword arguments for the job list readers: ``{}`` for an unrestricted
    caller, else the caller's readable groups and user name."""
    scope = await request_scope(request)
    if scope.unrestricted:
        return {}
    return {"group_ids": scope.read_groups, "launched_by": _caller_name(request)}


async def _require_job(request: Request, job_id: int, *, write: bool = False) -> dict:
    """The job; 404 when unknown or (scoped caller) a target is not readable,
    403 on ``write`` when a target is not writable."""
    job = await db.get_job(job_id)
    if not job:
        raise HTTPException(404, _JOB_NOT_FOUND)
    scope = await request_scope(request)
    if scope.restricted:
        name = _caller_name(request)
        if not await job_visible(scope, job, name):
            raise HTTPException(404, _JOB_NOT_FOUND)
        if write and not await job_visible(scope, job, name, write=True):
            raise HTTPException(403, READ_ONLY_DETAIL)
    return job


async def _require_input_scope(request: Request, schema: list[dict], values: dict) -> None:
    """For a scoped caller: host and inventory group inputs must be readable;
    one that is not answers like an input naming an unknown id (422)."""
    scope = await request_scope(request)
    if scope.unrestricted or not schema or not values:
        return
    errors: dict[str, str] = {}
    for fld in schema:
        name = fld.get("name")
        kind = fld.get("type")
        if name not in values or kind not in ("host", "group"):
            continue
        value = values[name]
        ref = value.get("id") if isinstance(value, dict) else value
        if ref is None or ref == "":
            continue
        label = fld.get("label") or name
        try:
            ref_id = int(ref)
        except TypeError, ValueError:
            continue
        if kind == "host":
            if ref_id not in (await scope.reach()).read_hosts:
                errors[name] = f"{label}: host {ref} does not exist."
        elif not scope.can_read_group(ref_id):
            errors[name] = f"{label}: inventory group {ref} does not exist."
    if errors:
        raise _input_error(job_inputs.JobInputError("Some inputs are not valid.", errors))


# ── Post-job SNMP re-probe ──────────────────────────────────────────────────


async def _reprobe_hosts_after_job(hosts: list[dict], credentials: dict, dry_run: bool):
    """After a live job, wait briefly then re-probe affected hosts via SNMP.

    Devices may briefly restart their SNMP agent when configuration is
    written (e.g. adding snmp-server host lines), which can cause the
    next scheduled discovery or monitoring poll to see the device as
    unreachable.  A short grace period followed by a targeted re-probe
    refreshes the SNMP engine-ID cache and keeps inventory in sync.
    """
    if dry_run:
        return
    # Only re-probe inventory hosts (skip ad-hoc IPs with id=None)
    real_hosts = [h for h in hosts if h.get("id") is not None and h.get("group_id") is not None]
    if not real_hosts:
        return

    await asyncio.sleep(_POST_JOB_REPROBE_DELAY)

    try:
        from netcontrol.routes.inventory import _sync_group_hosts
        from netcontrol.routes.snmp import _probe_discovery_target_snmp

        # Group hosts by their inventory group for efficient sync
        groups: dict[int, list[dict]] = {}
        for h in real_hosts:
            gid = h["group_id"]
            groups.setdefault(gid, []).append(h)

        for group_id, group_hosts in groups.items():
            discovered = []
            # The shared SNMP config goes only to a confirmed address.
            confirmed, _awaiting = split_by_confirmation(group_hosts)
            for h, snmp_cfg in state._hosts_with_snmp_config(confirmed, group_id):
                ip = h.get("ip_address")
                if not ip:
                    continue
                result = await _probe_discovery_target_snmp(ip, 5.0, snmp_cfg)
                if result is not None:
                    discovered.append(result)
            if discovered:
                await _sync_group_hosts(group_id, discovered, remove_absent=False)
                LOGGER.info(
                    "post-job reprobe: group %s - %d/%d hosts re-synced via SNMP",
                    group_id,
                    len(discovered),
                    len(group_hosts),
                )
    except Exception as exc:
        LOGGER.warning("post-job SNMP reprobe failed: %s", exc)


# ── Background job processor ─────────────────────────────────────────────────

# Serializes the dequeue→launch critical section. Queue kicks fire from many
# places (launch endpoints, done-callbacks, boot reconciliation); without this
# two concurrent kicks can both read the same 'queued' row during the long
# await chain before start_job() and both launch it against live devices.
_queue_dispatch_lock = asyncio.Lock()


async def _resolve_job_hosts(job: dict) -> list[dict]:
    """The inventory hosts a queued job targets, read when it starts: the
    stored host selection, else its dynamic group (resolved now, within the
    object scope of the user who launched it), else its inventory group.
    Ad-hoc addresses are added by the caller."""
    stored_host_ids = _stored_list(job, "host_ids")
    if stored_host_ids:
        return await db.get_hosts_by_ids(stored_host_ids)
    if job.get("remote_nonce") or job.get("workflow_run_id"):
        # A reviewed group's id is a label, never permission to expand its list.
        return []
    if job.get("dynamic_group_id"):
        scope = await scope_for_launcher(job.get("launched_by"))
        hosts = await resolve_group(int(job["dynamic_group_id"]), scope) or []
        if scope.restricted:
            # A job changes its targets: keep the hosts the launcher may change.
            hosts = [h for h in hosts if scope.can_write_group(h.get("group_id"))]
        LOGGER.info("job %s: dynamic group %s resolved to %d hosts", job.get("id"), job["dynamic_group_id"], len(hosts))
        return hosts
    if job.get("inventory_group_id"):
        return await db.get_hosts_for_group(job["inventory_group_id"])
    return []


async def _reviewed_targets_allowed(job: dict, hosts: list[dict]) -> bool:
    """A signed review fixes the targets, not the launcher's write access."""
    ids = set(_stored_list(job, "host_ids") or [])
    if ids != {host["id"] for host in hosts}:
        return False
    user = await db.get_user_by_username(job["launched_by"])
    if not user or unattended_refusal(user) or not {"jobs", "jobs.write"}.issubset(await _get_user_features(user)):
        return False
    scope = await scope_for_user(user)
    if scope.restricted and _stored_list(job, "ad_hoc_ips"):
        return False
    try:
        await require_host_ids(scope, ids, write=True)
    except HTTPException:
        return False
    return True


async def _process_job_queue():
    """Start queued jobs while concurrency allows.

    Loops because one kick may have several jobs to start (boot, a pre-start
    failure freeing the slot it never used). It ends: every round that goes
    on took one job out of 'queued', and the concurrency check stops it."""
    try:
        async with _queue_dispatch_lock:
            while await _process_job_queue_inner():
                pass
    except Exception as exc:
        LOGGER.exception("Queue processor error: %s", exc)


async def reap_interrupted_jobs(*, scheduled_only: bool) -> bool:
    """Report each interruption once, on the server that freed its queue slot."""
    try:
        orphaned = await db.reap_orphaned_running_jobs(scheduled_only=scheduled_only)
    except Exception as exc:
        LOGGER.warning("job reaper: failed to reset orphaned running jobs: %s", type(exc).__name__)
        return False
    for job_id in orphaned:
        try:
            await db.add_job_event(
                job_id,
                "error",
                "Job interrupted: the server stopped reporting. Check the devices before running it again.",
            )
        except Exception as exc:
            LOGGER.debug("job reaper: could not add event to job %s: %s", job_id, exc)
    if orphaned:
        LOGGER.warning(
            "job reaper: marked %d orphaned running job(s) as failed: %s",
            len(orphaned),
            orphaned,
        )
    return bool(orphaned)


async def reap_and_resume_jobs() -> None:
    """Reconcile remote jobs, fail interrupted local jobs and drain the queue
    at boot. Another server may still be running an open schedule's job."""
    global _shutting_down
    _shutting_down = False
    await remote_jobs.takeover()
    await reap_interrupted_jobs(scheduled_only=False)
    await _process_job_queue()


async def drain_running_jobs(grace_seconds: float | None = None) -> None:
    """Wait for in-flight job tasks to finish on shutdown (SIGTERM).

    Gives a firmware push / config deploy a brief grace window to complete
    rather than being severed mid-device-write when the event loop tears
    down. Leave unfinished local jobs as-is rather than cancel mid-write.
    A scheduled job keeps its hold until its runner finishes or stops reporting.
    """
    global _shutting_down
    _shutting_down = True  # stop the done-callback from launching new jobs
    if grace_seconds is None:
        grace_seconds = float(os.getenv("APP_SHUTDOWN_JOB_GRACE_SECONDS", "15"))
    async with _running_tasks_lock:
        tasks = list(_running_job_tasks.values())
    if not tasks:
        return
    LOGGER.info(
        "shutdown: waiting up to %.0fs for %d in-flight job(s) to finish",
        grace_seconds,
        len(tasks),
    )
    _, pending = await asyncio.wait(tasks, timeout=grace_seconds)
    if pending:
        for jid, task in list(_running_job_tasks.items()):
            if task in pending:
                await remote_jobs.fence(jid)
        LOGGER.warning(
            "shutdown: %d job(s) still running after the grace window; "
            "they will be reconciled by the reaper on next boot",
            len(pending),
        )


def queue_is_draining() -> bool:
    """Whether the server is shutting down and starts no new work."""
    return _shutting_down


async def kick_job_queue() -> None:
    """Start what is queued and may start now (jobs stored without a kick,
    or whose kick was lost with a server)."""
    await _process_job_queue()


async def announce_schedule_cancellation(job_id: int, message: str) -> None:
    """Tell viewers after the schedule transaction has cancelled a waiting job."""
    try:
        await _emit_job_event(job_id, "warning", message)
    except Exception:
        LOGGER.exception("Could not log the schedule cancellation for job %s", job_id)
    await _complete_job_stream(job_id, "cancelled")


async def cancel_late_scheduled_jobs(*, job_id: int | None = None) -> list[int]:
    """Cancel the jobs schedules made that did not start before their
    deadline and still await approval or are queued (``job_id``: only that
    one), and tell their viewers why. Returns the cancelled job ids."""
    cancelled = await db.expire_job_schedule_runs(await db.database_utc_now(), job_id=job_id)
    for late_id in cancelled:
        await announce_schedule_cancellation(late_id, job_schedule_guard.START_DEADLINE_LINE)
    return cancelled


async def _queue_may_start_a_job() -> bool:
    """Whether the queue starts jobs now: not while shutting down, and not at
    the concurrency limit."""
    if _shutting_down:
        # Don't start new work while the process is draining for shutdown.
        return False
    running = await db.get_running_job_count()
    if running >= _MAX_CONCURRENT_JOBS:
        LOGGER.debug("Queue: max concurrency reached (%d/%d)", running, _MAX_CONCURRENT_JOBS)
        return False
    return True


def _template_changed_since_launch(job: dict, tpl: dict, variants: list[dict]) -> bool:
    """Whether ``job`` was created with other template text than ``tpl`` and
    its ``variants`` hold now (``template_sha256``, set by ``create_job``).
    A job without a stored digest (created before it was recorded) runs
    with the current text."""
    pinned = job.get("template_sha256")
    return bool(pinned) and pinned != db.template_text_digest(tpl, variants)


def _template_changed_message(name: str) -> str:
    return (
        f'Not started: template "{name}" was changed after this job was launched. '
        "Launch the job again to run the new text."
    )


async def _dependencies_of(job: dict) -> tuple[bool, dict[int, str]]:
    """What a queued job's dependencies allow: whether it still waits for
    one, and the ones that ended without success (job id -> status). A job
    with such a dependency can never start: nothing turns an ended job into
    a success (a retry is a new job)."""
    if not _stored_list(job, "depends_on"):
        return False, {}
    unmet = await db.get_unmet_job_dependencies(job["id"])
    ended = {dep: status for dep, status in unmet.items() if status not in _LIVE_JOB_STATUSES}
    return bool(unmet), ended


async def _process_job_queue_inner() -> bool:
    """Start, or fail before it starts, the next eligible queued job.

    True when a job left 'queued' this way, so the caller tries the next
    one; False when there is nothing more to do now.

    The queued jobs are taken in their order. One that waits for a
    dependency is passed over, so the jobs behind it are not held up. One
    whose dependency ended without success is failed, where it used to stay
    queued for good. A job whose preparation raises is failed too (the
    message names only the exception type: its text can hold secrets)
    instead of staying queued and being picked again by every later kick."""
    if not await _queue_may_start_a_job():
        return False
    for queued in await db.get_queued_jobs():
        waits, ended = await _dependencies_of(queued)
        if ended:
            if queued.get("remote_plan"):
                await remote_jobs.fence(queued["id"])
                await _complete_job_stream(queued["id"], "failed")
                return True
            listed = ", ".join(f"#{dep} ({status})" for dep, status in sorted(ended.items()))
            await _fail_queued_job(queued["id"], f"Not started, because a job it depends on did not succeed: {listed}")
            return True
        if not waits:
            return await _prepare_and_start(queued)
    LOGGER.debug("Queue: no queued job can start now")
    return False


async def _prepare_and_start(next_job: dict) -> bool:
    """Start a picked job, or fail it; ``_process_job_queue_inner`` returns
    what this returns."""
    job_id = next_job["id"]
    try:
        if not next_job.get("remote_plan"):
            await _open_job_backlog(job_id)
        return await _start_queued_job(next_job)
    except Exception as exc:
        LOGGER.exception("Queue: job %d could not be started", job_id)
        try:
            # It may have been started already: fail it from running too.
            await _fail_queued_job(
                job_id,
                f"The job could not be started ({type(exc).__name__}). The server log has the details.",
                only_from=_ACTIVE_JOB_STATUSES,
            )
        except Exception:
            LOGGER.exception("Queue: job %d could not be marked failed either; waiting for the next kick", job_id)
            await _drop_job_backlog(job_id)
            return False
        return True


async def _release_unstarted_job_stream(job_id: int) -> None:
    """The stream of a job the queue picked but did not start because it
    was no longer queued: ended if the job has finished (cancelled while it
    was prepared), else only its backlog is dropped."""
    current = await db.get_job(job_id)
    status = current["status"] if current else None
    if status in _LIVE_JOB_STATUSES:
        await _drop_job_backlog(job_id)
    elif status:
        await _complete_job_stream(job_id, status)
    else:
        await _end_job_stream(job_id)


async def _announce_job_start(job_id: int, started: bool) -> bool:
    """Tell viewers about a successful queued-to-running transition.

    False when the job was no longer queued (a cancel, or a concurrent kick):
    someone else owns it now, so no second runner is launched."""
    if not started:
        LOGGER.warning("Queue: job %d was no longer queued at start; skipping launch", job_id)
        await _release_unstarted_job_stream(job_id)
        return False
    await _broadcast_to_job_sockets(job_id, {"type": "job_status", "job_id": job_id, "status": "running"})
    return True


async def _start_queued_job(next_job: dict) -> bool:
    """Prepare and launch a picked job; True when it left 'queued' (started
    or failed), False when it was no longer queued at start."""
    job_id = next_job["id"]
    if next_job.get("remote_plan") is not None:
        return await remote_jobs.start(next_job)
    LOGGER.info(
        "Queue: processing job %d (playbook_id=%s, group_id=%s, host_ids=%s, ad_hoc_ips=%s)",
        job_id,
        next_job.get("playbook_id"),
        next_job.get("inventory_group_id"),
        next_job.get("host_ids"),
        next_job.get("ad_hoc_ips"),
    )

    # Fetch all the info needed to run this job
    playbook = await db.get_playbook(next_job["playbook_id"])
    if not playbook:
        await _fail_queued_job(job_id, "Playbook not found")
        return True
    if not await _launcher_may_run(playbook, next_job.get("launched_by")):
        await _fail_queued_job(job_id, f"{_ANSIBLE_ADMIN_ONLY}; the job's launcher is not an admin")
        return True
    if next_job.get("ansible_environment_id") is not None and playbook.get("type") != "ansible":
        await _fail_queued_job(job_id, "The task is no longer an Ansible task. Review it before launching again.")
        return True

    hosts = await _resolve_job_hosts(next_job)

    # A job a schedule made starts only in time, as its creator still, and
    # outside a blocking maintenance window (checked again, now).
    refusal = await job_schedule_guard.scheduled_start_refusal(next_job, hosts)
    if refusal:
        await _fail_queued_job(job_id, refusal)
        return True
    if next_job.get("remote_nonce") or next_job.get("workflow_run_id"):
        if not await _reviewed_targets_allowed(next_job, hosts):
            await _fail_queued_job(job_id, "A reviewed device is missing or the launcher no longer has write access.")
            return True

    # Reconstruct ad-hoc host dicts from stored IPs
    if next_job.get("ad_hoc_ips"):
        try:
            ad_hoc_list = json.loads(next_job["ad_hoc_ips"])
            for ip in ad_hoc_list:
                hosts.append(
                    {
                        "id": None,
                        "hostname": ip,
                        "ip_address": ip,
                        "device_type": "cisco_ios",
                        "group_id": None,
                    }
                )
        except (json.JSONDecodeError, TypeError) as exc:
            LOGGER.warning("job %s: failed to parse stored ad_hoc_ips: %s", job_id, exc)

    if not hosts:
        await _fail_queued_job(job_id, "No hosts found for this job")
        return True

    # Get credentials - use job-specific, then app-wide default.  Revalidate
    # ownership against the job's original submitter (launched_by) so a queued
    # job can never execute with a credential the submitter doesn't own.
    credentials = None
    cred_id = next_job.get("credential_id") or state.AUTH_CONFIG.get("default_credential_id")
    if cred_id:
        try:
            cred = await require_credential_access(
                cred_id,
                submitter_username=next_job.get("launched_by") or None,
            )
            credentials = device_login(cred)
        except HTTPException as exc:
            await _fail_queued_job(job_id, f"Credential check failed: {exc.detail}")
            return True
        except RuntimeError as exc:
            # The stored password or enable secret cannot be read: the
            # server runs with another encryption key than the one that
            # stored them (a database moved to a new install without its key
            # file), or an external secret did not resolve. The message is
            # written for the user and holds no secret.
            LOGGER.warning("job %s: credential %s cannot be decrypted: %s", job_id, cred_id, exc)
            await _fail_queued_job(job_id, f"Credential check failed: {exc}")
            return True
    if not credentials:
        await _fail_queued_job(
            job_id,
            "No credential configured - set a default credential in Settings or select one when launching the job",
        )
        return True
    # A shared credential (the default or a service credential) never goes to
    # an inventory host whose address awaits an admin's confirmation. The job
    # runs after its launch request, for the stored launcher (deferred use):
    # the launcher's own credential goes only to an inventory host whose
    # address the launcher set or an admin confirmed. Addresses typed into
    # the launch (ad hoc, no host row) were the launcher's choice.
    awaiting = [h for h in hosts if h.get("id") is not None and not may_send_credential(h, cred, deferred=True)]
    if awaiting:
        hosts = [h for h in hosts if h.get("id") is None or may_send_credential(h, cred, deferred=True)]
        reason = ADDRESS_AWAITING_CONFIRMATION if credential_is_shared(cred) else ADDRESS_NOT_SET_BY_OWNER
        await _emit_job_event(
            job_id,
            "warning",
            f"Skipped {len(awaiting)} host(s), {reason}: {name_hosts(awaiting)}",
        )
        if not hosts:
            await _fail_queued_job(job_id, "No host left to run on")
            return True

    # Get template commands.  ``template_commands`` is the flat generic
    # body used by every legacy playbook.  ``template_by_device_type``
    # maps each distinct host device_type in this job to the body that
    # resolve_template_for_device_type() picked for it (vendor-specific
    # variant, else the generic sibling) - so a mixed-vendor group runs
    # the right SNMPv3 syntax per host from one selected template.
    template_commands = []
    template_by_device_type: dict[str, list[str]] = {}
    if next_job.get("template_id"):
        tpl = await db.get_template(next_job["template_id"])
        if tpl:
            template_commands = _template_lines(tpl["content"])
            # Resolve the per-device_type bodies.  This runs on the
            # queued→running critical path, so do it off exactly two
            # queries: the selected row (above) plus every row sharing
            # its name, then resolve each device_type in memory with
            # the same rule as resolve_template_for_device_type().
            # (Looping that DB call once per device_type instead would
            # cost ~3 database round-trips each - the launch
            # latency the operator reported.)
            variants = await db.get_template_variants(tpl["name"])
            if _template_changed_since_launch(next_job, tpl, variants):
                await _fail_queued_job(job_id, _template_changed_message(tpl["name"]))
                return True
            seen_dts = {h.get("device_type") or "" for h in hosts}
            for dt in seen_dts:
                resolved = db.resolve_variant_in_memory(tpl, variants, dt)
                template_by_device_type[dt] = _template_lines(resolved["content"])

    # Resolve {{secret.NAME}} placeholders in every command body (the
    # flat one and each per-device_type variant).  Secrets are resolved
    # before any device is touched; a single missing secret fails the
    # whole job rather than silently shipping an unresolved placeholder
    # to a subset of hosts.
    _secret_redact_values: set[str] = set()
    _all_bodies = [template_commands, *template_by_device_type.values()]
    _needs_secrets = any(b and has_secret_references("\n".join(b)) for b in _all_bodies)
    stored_inputs = _stored_params(next_job.get("parameters"))
    # Each secret's usable_by rule is applied to the launcher as they are
    # now (an admin may have tightened it, or the launcher lost a role or an
    # access group, since launch); a refused secret reads as a missing one.
    launcher: tuple[str, list[int]] = ("", [])
    if _needs_secrets or _params_use_secrets(stored_inputs):
        # Re-checked here: the launcher may have lost the admin role, the
        # host may have left the inventory, or the job came from a preset.
        refused = await _launcher_secret_targets_refused(next_job, hosts)
        if refused:
            await _fail_queued_job(job_id, _secrets_need_inventory(refused))
            return True
        launcher = await job_inputs.launcher_permissions(next_job.get("launched_by"))
    if _needs_secrets:
        try:
            # One fetch per secret for every body: the values scrubbed from
            # the log are exactly the values pushed.
            _resolved_bodies, _body_values = await resolve_secret_bodies(_all_bodies, user=launcher)
            template_commands = _resolved_bodies[0]
            for dt, body in zip(list(template_by_device_type), _resolved_bodies[1:], strict=True):
                template_by_device_type[dt] = body
            _secret_redact_values |= _body_values
            await _emit_job_event(job_id, "info", "Secret variables resolved successfully")
        except SecretResolutionError as exc:
            # The job log is readable by the launcher: no names (see SECRET_UNAVAILABLE).
            LOGGER.warning("job %s: unresolved secret variable(s): %s", job_id, ", ".join(exc.missing))
            await _fail_queued_job(
                job_id,
                _secret_failure(
                    exc, f"{SECRET_UNAVAILABLE}. Check the template against Credentials → Secret Variables."
                ),
            )
            return True

    # Resolve dry_run: the DB stores 1/0; treat NULL or missing as dry-run (safe default)
    raw_dry_run = next_job.get("dry_run")
    dry_run = raw_dry_run != 0  # Only False when explicitly stored as 0
    LOGGER.info(
        "job %s: dry_run raw=%r resolved=%s playbook=%s hosts=%d",
        job_id,
        raw_dry_run,
        dry_run,
        playbook.get("name", "?"),
        len(hosts),
    )

    # Record the mode as the first job event so it's always visible in output
    mode_label = (
        "DRY-RUN (simulation only - no changes will be made)" if dry_run else "LIVE MODE - changes WILL be applied"
    )
    await _emit_job_event(job_id, "info", f"Job mode: {mode_label}")

    pb_type = playbook.get("type", "python")

    # Typed inputs are stored with secret fields as {{secret.NAME}}
    # references; decrypt them only now, and scrub the values from the log.
    try:
        job_parameters, input_redact = await job_inputs.resolve_secret_inputs(stored_inputs, user=launcher)
    except SecretResolutionError as exc:
        LOGGER.warning("job %s: unresolved secret input(s): %s", job_id, ", ".join(exc.missing))
        await _fail_queued_job(job_id, _secret_failure(exc, f"{SECRET_UNAVAILABLE} (a job input)."))
        return True
    _secret_redact_values |= input_redact
    # The device credential's password and enable secret are scrubbed from
    # the output too (a task or command may print them).
    _secret_redact_values |= {v for v in (credentials.get("password"), credentials.get("secret")) if v}

    if pb_type == "ansible":
        # ── Ansible playbook path ──
        if not ANSIBLE_RUNNER_AVAILABLE:
            await _fail_queued_job(job_id, "ansible-runner is not installed on the server")
            return True
        if not playbook.get("content", "").strip():
            await _fail_queued_job(job_id, "Ansible playbook has no YAML content")
            return True
        group = await db.get_group(next_job["inventory_group_id"])
        group_name = group["name"] if group else "plexus_targets"
        try:
            environment = await db.start_ansible_job(job_id)
        except LookupError:
            await _fail_queued_job(job_id, "The selected Ansible environment is no longer available.")
            return True
        if not await _announce_job_start(job_id, environment is not None):
            return False
        return await _start_local_runner(
            job_id,
            _run_ansible_job,
            playbook["content"],
            hosts,
            credentials,
            group_name,
            dry_run,
            extra_vars=job_parameters,
            environment=environment,
            secret_redact_values=_secret_redact_values,
        )

    # ── Python playbook path ──
    pb_class = get_playbook_class(playbook["filename"])
    if not pb_class:
        await _fail_queued_job(job_id, f"No runner for '{playbook['filename']}'")
        return True
    if not await _announce_job_start(job_id, await db.start_job(job_id)):
        return False
    return await _start_local_runner(
        job_id,
        _run_job,
        pb_class,
        hosts,
        credentials,
        template_commands,
        dry_run,
        _secret_redact_values,
        job_parameters,
        template_by_device_type,
    )


async def track_job(job_id: int, task: asyncio.Task) -> bool:
    """One queue slot per running parent, released when its runner exits."""
    async with _running_tasks_lock:
        _running_job_tasks[job_id] = task

    def _on_done(t):
        async def _cleanup():
            async with _running_tasks_lock:
                _running_job_tasks.pop(job_id, None)
            await _process_job_queue()

        supervise_task(asyncio.ensure_future(_cleanup()), f"job {job_id} cleanup")

    task.add_done_callback(_on_done)
    return True


# ── Job runners ──────────────────────────────────────────────────────────────


_JOB_HEARTBEAT_SECONDS = 15


async def _job_heartbeat_loop(job_id: int) -> None:
    while True:
        await asyncio.sleep(_JOB_HEARTBEAT_SECONDS)
        try:
            if not await db.renew_job_runner(job_id):
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("Could not renew job %s heartbeat: %s", job_id, type(exc).__name__)


async def _start_local_runner(job_id: int, runner: Callable[..., Awaitable[None]], *args, **kwargs) -> bool:
    """Check the claim inside the task, after change recording and announcement.

    Start renewal with the runner itself: the boot queue can already be
    changing devices long before the app starts its background loops.
    """
    ready = asyncio.Event()

    async def _run():
        scheduled = await db.renew_job_runner(job_id)
        if scheduled is None:
            await _release_unstarted_job_stream(job_id)
            return
        ready.set()
        if not scheduled:
            await runner(job_id, *args, **kwargs)
            return

        heartbeat = asyncio.create_task(_job_heartbeat_loop(job_id), name=f"job {job_id} heartbeat")
        try:
            await runner(job_id, *args, **kwargs)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    task = asyncio.create_task(_run())
    await track_job(job_id, task)
    # The queue waits for the claim check, not for device work. Also wake
    # it on cancellation or a failed check, including before the first await.
    task.add_done_callback(lambda _: ready.set())
    await ready.wait()
    if task.done() and not task.cancelled():
        task.result()
    return True


async def _run_ansible_job(
    job_id: int,
    playbook_content: str,
    hosts: list[dict],
    credentials: dict,
    group_name: str,
    dry_run: bool,
    extra_vars: dict | None = None,
    secret_redact_values: set[str] | None = None,
    environment: dict | None = None,
):
    """Background task: execute Ansible playbook, store events, broadcast via WebSocket."""
    event_writer = _JobEventWriter(job_id)
    output = _JobOutputScrubber(job_id, secret_redact_values)

    async def on_event(event: LogEvent):
        event = output.scrub(event)
        event_writer.enqueue(event)
        await _broadcast_to_job_sockets(job_id, event.to_dict())

    job_succeeded = False
    final_status = "failed"
    try:
        result = await execute_ansible_playbook(
            playbook_content=playbook_content,
            hosts=hosts,
            credentials=credentials,
            group_name=group_name,
            dry_run=dry_run,
            extra_vars=extra_vars or None,
            event_callback=on_event,
            job_id=job_id,
            selected_environment=environment,
        )
        await output.flush(event_writer)
        await event_writer.close()
        final_status = await _finish_with_outputs(job_id, result, hosts, secret_redact_values)
        job_succeeded = final_status == "success"
    except asyncio.CancelledError:
        final_status = "cancelled"
        try:
            event = LogEvent(level="warning", message=_JOB_CANCELLED_LINE)
            if event_writer.closed:
                await db.add_job_event(job_id, event.level, event.message, event.host)
            else:
                await on_event(event)
            await output.flush(event_writer)
            await event_writer.close()
        except Exception:
            LOGGER.exception("job %s: failed to persist Ansible cancellation event", job_id)
        await db.cancel_job(job_id, "system")
    except Exception as e:
        try:
            await on_event(LogEvent(level="error", message=f"Fatal error: {e}"))
            await output.flush(event_writer)
            await event_writer.close()
        except Exception:
            LOGGER.exception("job %s: failed to persist final Ansible event batch", job_id)
        await db.finish_job(job_id, status="failed", hosts_failed=len(hosts))
    finally:
        try:
            await event_writer.close()
        except Exception:
            LOGGER.exception("job %s: failed to close Ansible event writer", job_id)

    # Tell WebSocket clients the job is done and how it ended.
    await _complete_job_stream(job_id, final_status)

    # Re-probe affected hosts via SNMP after a successful live job.
    if job_succeeded:
        supervise_task(
            asyncio.ensure_future(_reprobe_hosts_after_job(hosts, credentials, dry_run)), "job SNMP re-probe"
        )


async def _run_job(
    job_id: int,
    pb_class: type,
    hosts: list[dict],
    credentials: dict,
    template_commands: list[str],
    dry_run: bool,
    secret_redact_values: set[str] | None = None,
    parameters: dict | None = None,
    template_by_device_type: dict[str, list[str]] | None = None,
):
    """Background task: execute playbook, store events, broadcast via WebSocket."""
    event_writer = _JobEventWriter(job_id)
    output = _JobOutputScrubber(job_id, secret_redact_values)

    async def on_event(event: LogEvent):
        # Scrub any secret values from the log message before persisting
        event = output.scrub(event)

        # Queue persistence without blocking playbook execution on a commit.
        event_writer.enqueue(event)

        # Broadcast to WebSocket subscribers
        await _broadcast_to_job_sockets(job_id, event.to_dict())

    devices_changed = False
    final_status = "failed"
    try:
        result = await execute_playbook(
            pb_class,
            hosts,
            credentials,
            template_commands,
            dry_run,
            on_event,
            parameters=parameters,
            template_by_device_type=template_by_device_type,
        )
        await output.flush(event_writer)
        await event_writer.close()
        # The device results (counts, status) are the runner's: it reads
        # them from the same events this job stored.
        final_status = await _finish_with_outputs(job_id, result, hosts, secret_redact_values, python_playbook=True)
        # A partial job changed the devices that finished.
        devices_changed = final_status in (STATUS_SUCCESS, STATUS_PARTIAL)
    except asyncio.CancelledError:
        final_status = "cancelled"
        try:
            event = LogEvent(level="warning", message=_JOB_CANCELLED_LINE)
            if event_writer.closed:
                await db.add_job_event(job_id, event.level, event.message, event.host)
            else:
                await on_event(event)
            await output.flush(event_writer)
            await event_writer.close()
        except Exception:
            LOGGER.exception("job %s: failed to persist cancellation event", job_id)
        await db.cancel_job(job_id, "system")
    except Exception as e:
        try:
            await on_event(LogEvent(level="error", message=f"Fatal error: {e}"))
            await output.flush(event_writer)
            await event_writer.close()
        except Exception:
            LOGGER.exception("job %s: failed to persist final event batch", job_id)
        await db.finish_job(job_id, status="failed", hosts_failed=len(hosts))
    finally:
        try:
            await event_writer.close()
        except Exception:
            LOGGER.exception("job %s: failed to close event writer", job_id)

    # Tell WebSocket clients the job is done and how it ended, so an open
    # job window shows the status the job list will.
    await _complete_job_stream(job_id, final_status)

    # Re-probe affected hosts via SNMP after a live job that changed devices
    # so that any transient SNMP agent restart doesn't leave inventory stale.
    if devices_changed:
        supervise_task(
            asyncio.ensure_future(_reprobe_hosts_after_job(hosts, credentials, dry_run)), "job SNMP re-probe"
        )


# ── Job REST routes ──────────────────────────────────────────────────────────


@router.get("/api/jobs")
@scoped("list")
async def list_jobs(request: Request, limit: int = Query(50, ge=1, le=200)):
    return await db.get_all_jobs(limit=limit, **await _job_list_filter(request))


@router.get("/api/jobs/queue")
@scoped("list")
async def get_job_queue(request: Request):
    """Get all queued and running jobs with queue positions (a scoped caller:
    the jobs it may see, counted over those only)."""
    queue = await db.get_job_queue(**await _job_list_filter(request))
    running_count = sum(1 for j in queue if j["status"] == "running")
    queued_count = sum(1 for j in queue if j["status"] == "queued")
    return {
        "max_concurrent": _MAX_CONCURRENT_JOBS,
        "running": running_count,
        "queued": queued_count,
        "jobs": queue,
    }


# ── Approvals ────────────────────────────────────────────────────────────────


async def _require_approver(request: Request) -> str:
    """403 unless the caller holds ``jobs.approve`` (admins and the API token
    always do); the caller's user name (``""`` for the API token)."""
    features = await caller_features(request)
    if features is not None and JOB_APPROVE_FEATURE not in features:
        raise HTTPException(403, f"Access denied for feature '{JOB_APPROVE_FEATURE}'")
    return _caller_name(request)


@router.get("/api/jobs/approvals")
@scoped("list")
async def list_job_approvals(request: Request, limit: int = Query(200, ge=1, le=500)):
    """Jobs awaiting approval that the caller may decide: within the
    caller's object scope (every target writable) and not launched by the
    caller (no self-approval; the API token's own jobs carry its reserved
    name)."""
    user = await _require_approver(request)
    scope = await request_scope(request)
    scope_filter = {} if scope.unrestricted else {"group_ids": scope.write_groups, "launched_by": user}
    pending = await db.get_jobs_pending_approval(exclude_launched_by=user or API_TOKEN_USER, limit=limit, **scope_filter)
    return [_review_job(job) for job in pending]


def _review_job(job: dict) -> dict:
    job.pop("remote_nonce", None)
    if job.get("remote_plan"):
        job["remote_plan"] = json.dumps(remote_jobs.review_plan(json.loads(job["remote_plan"])))
    return job


async def _decide_job(job_id: int, body: ApprovalDecision, request: Request, *, approve: bool) -> dict:
    """Approve or deny a job awaiting approval: the caller needs
    ``jobs.approve`` and every target writable, and may not decide a job
    they launched (four-eyes, admins included, like deployments)."""
    job = await _require_job(request, job_id, write=True)
    user = await _require_approver(request)
    if job["status"] != db.JOB_PENDING_APPROVAL:
        verb = "approve" if approve else "deny"
        raise HTTPException(400, f"Cannot {verb} job with status '{job['status']}'")
    require_different_approver(user, job.get("launched_by"), requester_label="requester")
    if approve and job.get("remote_plan"):
        await remote_jobs.revalidate(job)
    if approve and await cancel_late_scheduled_jobs(job_id=job_id):
        # An approval never revives a start that is over.
        raise HTTPException(409, f"{job_schedule_guard.START_DEADLINE_LINE} The job was cancelled.")
    comment = body.comment.strip()
    if not await db.decide_job_approval(job_id, approve=approve, decided_by=user, comment=comment):
        raise HTTPException(409, "The job is no longer awaiting approval")
    who = user or "API token"
    level = "info" if approve else "warning"
    message = f"{'Approved' if approve else 'Denied'} by {who}" + (f": {comment}" if comment else "")
    # Viewers of the pending job see the decision; a denied job is finished.
    await _emit_job_event(job_id, level, message)
    if not approve:
        await _complete_job_stream(job_id, db.JOB_DENIED)
    await _audit(
        "jobs",
        "job.approved" if approve else "job.approval_denied",
        user=user,
        detail=decision_audit_detail(f"id={job_id}", comment),
        correlation_id=_corr_id(request),
    )
    if approve:
        supervise_task(asyncio.ensure_future(_process_job_queue()), "job queue")
    status = "queued" if approve else db.JOB_DENIED
    return {"ok": True, "job_id": job_id, "status": status, "approval_status": "approved" if approve else "denied"}


@approvals_router.post("/api/jobs/{job_id}/approve")
@scoped("job")
async def approve_job(job_id: int, body: ApprovalDecision, request: Request):
    """Approve a job awaiting approval; it is queued and runs as usual."""
    return await _decide_job(job_id, body, request, approve=True)


@approvals_router.post("/api/jobs/{job_id}/deny")
@scoped("job")
async def deny_job(job_id: int, body: ApprovalDecision, request: Request):
    """Deny a job awaiting approval; it ends in ``denied`` and never runs."""
    return await _decide_job(job_id, body, request, approve=False)


@router.get("/api/jobs/{job_id}")
@scoped("job")
async def get_job(job_id: int, request: Request):
    job = await _require_job(request, job_id)
    await require_owner_or_admin(request, job.get("launched_by"))
    if job.get("remote_plan"):
        job["attempts"] = await db.remote_job_results(job_id)
    return _review_job(job)


@router.get("/api/jobs/{job_id}/events")
@scoped("job")
async def get_job_events(job_id: int, request: Request, limit: int = Query(default=10000, ge=1, le=100000)):
    job = await _require_job(request, job_id)
    await require_owner_or_admin(request, job.get("launched_by"))
    events = await db.get_job_events(job_id, limit)
    raw = await _reads_raw_output(
        await has_raw_config_feature(request), await request_scope(request), job, _caller_name(request)
    )
    return events if raw else redact_log_events(events)


@dataclass(frozen=True)
class LaunchPlan:
    """A launch request that passed every launch check for its caller
    (``plan_launch``): what ``create_job`` stores."""

    playbook: dict
    ansible_environment_id: int | None
    dry_run: bool
    host_count: int
    inventory_group_id: int | None
    host_ids: list[int] | None
    dynamic_group_id: int | None
    ad_hoc_ips: list[str] | None
    # The inputs coerced against the playbook's schema, before host, group
    # and secret inputs become what a job stores (a saved job keeps these,
    # so every launch checks the references again).
    inputs: dict
    # The inputs as the job stores them (``job_inputs.resolve_references``).
    parameters: dict
    priority: int
    # The inventory hosts the launch resolved to now (a dynamic group
    # included) and the inventory group of each (``None``: a host in no
    # group, or an ad-hoc address).
    target_host_ids: tuple[int, ...] = ()
    target_group_ids: tuple[int | None, ...] = ()


async def plan_launch(
    body: JobLaunch, request: Request, *, credential: bool = True, deferred_inputs: frozenset[str] = frozenset()
) -> LaunchPlan:
    """Every check of a job launch, for the caller of ``request``: the
    playbook and its run and commit rules, write access to every target,
    the credential, the inputs and every secret reference. Raises the
    launch refusals; stores nothing.

    The one place these are checked: ``POST /api/jobs/launch`` and a saved
    job's launch both go through it. ``credential=False`` leaves the
    credential out: saving a saved job or checking a workflow. Only in this
    preview may a workflow supply missing inputs later through bindings;
    stored values and defaults still have to pass every launch check."""
    session = _get_session(request)
    LOGGER.debug(
        "JobLaunch request: playbook_id=%s host_ids=%s inventory_group_id=%s",
        body.playbook_id,
        body.host_ids,
        body.inventory_group_id,
    )

    # Validate playbook exists
    playbook = await db.get_playbook(body.playbook_id)
    if not playbook:
        raise HTTPException(404, "Playbook not found")

    await _require_playbook_launch(request, playbook)

    selected = body.ansible_environment_id
    if selected is None:
        selected = playbook.get("ansible_environment_id")
    env_id = await checked_environment_id(playbook.get("type", "python"), selected)

    # ``commit`` wins over the legacy ``dry_run`` flag; a dry run is the default.
    dry_run = (not body.commit) if body.commit is not None else body.dry_run
    if dry_run and not playbook_supports_dry_run(playbook):
        raise HTTPException(
            422,
            detail={
                "message": f"'{playbook['name']}' has no dry-run mode; run it with commit after confirming.",
                "fields": {"commit": "This job cannot preview changes; it must be run with commit."},
            },
        )
    await _require_job_permission(request, playbook, commit=not dry_run)

    # Get hosts - from selected host_ids, ad-hoc IPs, or inventory_group_id
    hosts = []
    ad_hoc_hosts = []
    inventory_group_id = None

    if body.host_ids:
        await require_host_ids(request, body.host_ids, write=True)
        hosts = await db.get_hosts_by_ids(body.host_ids)
        # Unrestricted callers pass the scope check even for deleted hosts.
        # Check the exact rows used by the plan before adding ad-hoc targets.
        if {h["id"] for h in hosts} != set(body.host_ids):
            message = "One or more selected hosts no longer exist. Choose the hosts again."
            raise HTTPException(422, detail={"message": message, "fields": {"targets": message}})
        inventory_group_id = hosts[0].get("group_id")
    elif body.inventory_group_id:
        await require_group(request, body.inventory_group_id, write=True, not_found="Inventory group not found")
        hosts = await db.get_hosts_for_group(body.inventory_group_id)
        if not hosts:
            raise HTTPException(400, NO_GROUP_HOSTS)
        inventory_group_id = body.inventory_group_id
    elif body.dynamic_group_id:
        # Checked now so the caller hears about an unknown or empty group;
        # the hosts are resolved again when the job starts.
        resolved = await resolve_group(body.dynamic_group_id, await request_scope(request))
        if resolved is None:
            raise HTTPException(404, "Dynamic group not found")
        if not resolved:
            raise HTTPException(400, NO_DYNAMIC_GROUP_HOSTS)
        await require_host_ids(request, [h.get("id") for h in resolved], write=True)
        hosts = resolved

    # Build synthetic host dicts for ad-hoc IPs
    if body.ad_hoc_ips:
        if any(ip.strip() for ip in body.ad_hoc_ips):
            # Addresses outside the inventory cannot be confined to a scope.
            await refuse_scoped(request)
        for ip in body.ad_hoc_ips:
            ip = ip.strip()
            if ip:
                _validate_ad_hoc_ip(ip)
                ad_hoc_hosts.append(
                    {
                        "id": None,
                        "hostname": ip,
                        "ip_address": ip,
                        "device_type": "cisco_ios",
                        "group_id": None,
                    }
                )
        hosts = hosts + ad_hoc_hosts

    if not hosts:
        raise HTTPException(400, "Must specify host_ids, ad_hoc_ips, inventory_group_id or dynamic_group_id")

    # Get credentials - use job-specific, then app-wide default.  The default
    # credential is only usable by callers who actually own it (or are admin);
    # it does not grant regular users implicit access to another user's creds.
    if credential:
        cred_id = body.credential_id or state.AUTH_CONFIG.get("default_credential_id")
        if not cred_id:
            raise HTTPException(
                400,
                "No credential configured - set a default credential in Settings or select one when launching the job",
            )
        # ``session`` is the cookie's, so None for the server API token: the
        # credential rule gets the token's session then (``credential_session``).
        cred = await require_credential_access(cred_id, session=credential_session(request))
        try:
            device_login(cred)
        except RuntimeError as exc:
            # Unreadable under this server's key (see _start_queued_job): refuse
            # with the reason instead of answering 500.
            raise HTTPException(400, f"Credential check failed: {exc}") from exc

    # Get template commands.  This is the pre-launch validation path:
    # it only checks that secret references resolve before the job is
    # queued.  Per-device_type variants are resolved at execution time
    # in _run_job, but a vendor-specific body can reference its own
    # secrets, so validate across every variant of the selected
    # template (by name) - not just the row the operator clicked.
    template_commands = await _template_command_lines(body.template_id)
    template_uses_secrets = bool(template_commands) and has_secret_references("\n".join(template_commands))

    # Validate the playbook can be executed
    pb_type = playbook.get("type", "python")
    if pb_type == "ansible":
        if not ANSIBLE_RUNNER_AVAILABLE:
            raise HTTPException(400, "Ansible runner is not installed on the server")
        if not playbook.get("content", "").strip():
            raise HTTPException(400, "Ansible playbook has no YAML content")
    elif not get_playbook_class(playbook["filename"]):
        raise HTTPException(400, f"No runner registered for '{playbook['filename']}'")

    # Validate the typed inputs against the playbook's schema (stored on the
    # row, else declared on the Python class) at launch, so the user sees
    # every error at once instead of mid-run in the job log. Host, group and
    # secret inputs must exist; secrets are stored as references only.
    schema, _source = effective_input_schema(playbook)
    if not credential and deferred_inputs:
        schema = [{**field, "required": False} if field.get("name") in deferred_inputs else field for field in schema]
    raw_inputs = body.inputs if body.inputs is not None else (body.parameters or {})
    coerced_params = _coerce_parameters(schema, raw_inputs)
    await _require_input_scope(request, schema, coerced_params)

    # Secrets go to ad-hoc addresses only for an admin; checked before any
    # secret is looked up so a refusal says nothing about which exist.
    await _require_secret_targets(
        request,
        body.ad_hoc_ips,
        uses_secrets=template_uses_secrets or _secret_inputs_given(schema, coerced_params),
    )

    # Every {{secret.NAME}} reference must exist and its usable_by rule must
    # allow the caller (dry-resolved, redacted: decrypted only at run time).
    caller = await job_inputs.user_permissions(session)
    if template_uses_secrets:
        await _require_secret_use(template_commands, caller)
    try:
        stored_params = await job_inputs.resolve_references(schema, coerced_params, user=caller)
    except job_inputs.JobInputError as exc:
        raise _input_error(exc)

    priority = max(0, min(4, body.priority))
    if body.depends_on and (await request_scope(request)).restricted:
        for dep_id in body.depends_on:
            await _require_job(request, int(dep_id))
    # Store specific host_ids so the queue processor targets only selected
    # hosts; a dynamic group stores the group instead (resolved at run time).
    dynamic_group_id = body.dynamic_group_id if not body.host_ids and not body.inventory_group_id else None
    selected_host_ids = None if dynamic_group_id else [h["id"] for h in hosts if h.get("id") is not None] or None
    # Store ad-hoc IPs separately so the queue processor can reconstruct them
    stored_ad_hoc = [ip.strip() for ip in body.ad_hoc_ips if ip.strip()] if body.ad_hoc_ips else None
    return LaunchPlan(
        playbook=playbook,
        ansible_environment_id=env_id,
        dry_run=dry_run,
        host_count=len(hosts),
        inventory_group_id=inventory_group_id,
        host_ids=selected_host_ids,
        dynamic_group_id=dynamic_group_id,
        ad_hoc_ips=stored_ad_hoc,
        inputs=coerced_params,
        parameters=stored_params,
        priority=priority,
        target_host_ids=tuple(int(h["id"]) for h in hosts if h.get("id") is not None),
        target_group_ids=tuple(sorted({h.get("group_id") for h in hosts}, key=lambda g: (g is None, g or 0))),
    )


async def launch_from_request(
    body: JobLaunch, request: Request, *, saved_job: dict | None = None, audit_context: str = ""
) -> dict:
    """Check a launch for the caller of ``request`` (``plan_launch``), store
    the job and kick the queue: ``{"job_id", "status"}``. ``saved_job``: the
    saved job (``id``, ``name``) the request was built from, kept on the job
    and in the audit line."""
    if body.run_from in ("assigned", "auto"):
        raise HTTPException(409, "Review the device destinations with the job preview before launching.")
    plan = await plan_launch(body, request)
    session = _get_session(request)
    playbook, dry_run, priority = plan.playbook, plan.dry_run, plan.priority
    launched_by = session["user"] if session else API_TOKEN_USER
    needs_approval = playbook_requires_approval(playbook)
    job_id = await db.create_job(
        body.playbook_id,
        plan.inventory_group_id,
        body.credential_id,
        body.template_id,
        dry_run,
        launched_by=launched_by,
        priority=priority,
        depends_on=body.depends_on,
        host_ids=plan.host_ids,
        ad_hoc_ips=plan.ad_hoc_ips,
        parameters=plan.parameters,
        ansible_environment_id=plan.ansible_environment_id,
        dynamic_group_id=plan.dynamic_group_id,
        approval_required=needs_approval,
        saved_job_id=saved_job["id"] if saved_job else None,
    )

    # Trigger queue processor to potentially start this job immediately (a
    # job awaiting approval is queued when it is approved).
    if not needs_approval:
        supervise_task(asyncio.ensure_future(_process_job_queue()), "job queue")

    await _audit(
        "jobs",
        "job.launch",
        user=launched_by,
        detail=(
            f"queued job {job_id} playbook='{playbook['name']}' hosts={plan.host_count} "
            f"mode={'dry-run' if dry_run else 'commit'} dry_run={dry_run} priority={priority} "
            f"inputs={sorted(plan.parameters)}"
            + (" approval=pending" if needs_approval else "")
            + (f" saved_job='{saved_job['name']}'" if saved_job else "")
            + (f" {audit_context}" if audit_context else "")
        ),
        correlation_id=_corr_id(request),
    )
    return {"job_id": job_id, "status": launch_status(needs_approval)}


@router.post("/api/jobs/remote/preview")
@scoped("hosts")
async def preview_remote_job(body: JobLaunch, request: Request):
    return await remote_jobs.launch(body, request)


class ConfirmRemoteJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    launch: JobLaunch
    confirmation: str = Field(min_length=1, max_length=1024)
    inspected: bool = Field(default=False, strict=True)


@router.post("/api/jobs/remote/launch", status_code=201)
@scoped("hosts")
async def launch_remote_job(body: ConfirmRemoteJob, request: Request):
    return await remote_jobs.launch(body.launch, request, body.confirmation, body.inspected)


@router.post("/api/jobs/launch", status_code=201)
@scoped("hosts")
async def launch_job(body: JobLaunch, request: Request):
    """
    Launch a playbook execution as a background task.
    Returns the job ID immediately. Connect to the WebSocket
    at /ws/jobs/{job_id} to stream real-time output.
    """
    return await launch_from_request(body, request)


async def _cancel_job(job_id: int, user: str) -> bool:
    """Cancel a job for ``user``, stop its runner and end its stream; False
    when the job could no longer be cancelled.

    Viewers get the cancellation line before ``job_complete``. A running
    job's runner writes it behind the job's last output and ends the stream
    itself, so the cancel waits for it (``_CANCEL_WIND_DOWN_SECONDS``; a
    runner that takes longer still stores the line). A job without a runner
    (awaiting approval, queued, being prepared) gets the line here."""
    job = await db.get_job(job_id)
    if job and job.get("remote_plan"):
        # A workflow cancellation must leave the watcher alive until every
        # issued device acknowledges the stop or its lease expires.
        if job["cancelled_at"] or job["status"] not in _CANCELLABLE_JOB_STATUSES:
            return False
        status = await remote_jobs.cancel(job_id, user)
        if status == "cancelled" and job["status"] != "running":
            await _complete_job_stream(job_id, status)
        return status in ("cancelled", "cancelling")
    async with _running_tasks_lock:
        task = _running_job_tasks.pop(job_id, None)
    if task and not task.done():
        task.cancel()

    if not await db.cancel_job(job_id, user):
        return False

    if task is None:
        await _emit_job_event(job_id, "warning", _JOB_CANCELLED_LINE)
    else:
        await asyncio.wait({task}, timeout=_CANCEL_WIND_DOWN_SECONDS)
    # Each send is bounded, so one wedged client socket can't stall the
    # teardown; a no-op when the runner has ended the stream.
    await _complete_job_stream(job_id, "cancelled")
    return True


@router.post("/api/jobs/{job_id}/cancel")
@scoped("job")
async def cancel_job_endpoint(job_id: int, request: Request):
    """Cancel a job that is awaiting approval, queued or running."""
    job = await _require_job(request, job_id, write=True)
    if job.get("remote_plan"):
        await require_owner_or_admin(request, job.get("launched_by"))
        user = _caller_name(request) or API_TOKEN_USER
        status = await remote_jobs.cancel(job_id, user)
        if not status:
            raise HTTPException(409, "The job dispatcher is unavailable.")
        if job["status"] in ("queued", db.JOB_PENDING_APPROVAL) and status == "cancelled":
            await _complete_job_stream(job_id, status)
            supervise_task(asyncio.ensure_future(_process_job_queue()), "job queue")
        await _audit("jobs", "job.cancel", user=user, detail=f"job {job_id}: {status}", correlation_id=_corr_id(request))
        return {"ok": True, "status": status}
    if job["status"] not in _CANCELLABLE_JOB_STATUSES:
        raise HTTPException(400, f"Cannot cancel job with status '{job['status']}'")

    await require_owner_or_admin(request, job.get("launched_by"))
    session = _get_session(request)
    user = session["user"] if session else ""

    if not await _cancel_job(job_id, user):
        raise HTTPException(400, "Job could not be cancelled")

    await _audit("jobs", "job.cancelled", user=user, detail=f"cancelled job {job_id}", correlation_id=_corr_id(request))

    # Try to start the next queued job
    supervise_task(asyncio.ensure_future(_process_job_queue()), "job queue")
    return {"ok": True}


@router.post("/api/jobs/{job_id}/retry", status_code=201)
@scoped("job")
async def retry_job_endpoint(job_id: int, request: Request):
    """Retry a failed, partial, cancelled or denied job by creating a new job
    with the same parameters and targets (awaiting approval again when its
    playbook needs it)."""
    job = await _require_job(request, job_id, write=True)
    if job.get("remote_plan"):
        raise HTTPException(409, "Check device outcomes and confirm a new assigned-poller plan.")
    if job["status"] not in ("failed", STATUS_PARTIAL, "cancelled", db.JOB_DENIED):
        raise HTTPException(
            400, f"Can only retry failed, partial, cancelled or denied jobs, current status: '{job['status']}'"
        )

    await require_owner_or_admin(request, job.get("launched_by"))
    playbook = await db.get_playbook(job["playbook_id"])
    if playbook:
        await _require_playbook_launch(request, playbook)
        await _require_job_permission(request, playbook, commit=not bool(job.get("dry_run", 1)))
        await _require_input_scope(request, effective_input_schema(playbook)[0], _stored_params(job.get("parameters")))
    await _require_stored_secrets(request, job)
    session = _get_session(request)
    user = session["user"] if session else API_TOKEN_USER

    needs_approval = playbook_requires_approval(playbook)
    new_job_id = await queue_job_from_spec(
        job_clone_spec(job), dry_run=bool(job.get("dry_run", 1)), launched_by=user, approval_required=needs_approval
    )

    await _audit(
        "jobs",
        "job.retry",
        user=user,
        detail=f"retried job {job_id} as new job {new_job_id}" + (" approval=pending" if needs_approval else ""),
        correlation_id=_corr_id(request),
    )
    return {"job_id": new_job_id, "status": launch_status(needs_approval), "retried_from": job_id}


@router.post("/api/jobs/{job_id}/rerun", status_code=201)
@scoped("job")
async def rerun_job_endpoint(job_id: int, request: Request):
    """Re-run a completed job with dry_run disabled (live mode).

    Works on any finished job (completed, failed, cancelled).  Clones the
    original parameters but forces ``dry_run=False``.
    """
    job = await _require_job(request, job_id, write=True)
    if job.get("remote_plan"):
        raise HTTPException(409, "Check device outcomes and confirm a new assigned-poller plan.")
    if job["status"] in _CANCELLABLE_JOB_STATUSES:
        raise HTTPException(400, f"Job is still {job['status']} - wait for it to finish first")

    await require_owner_or_admin(request, job.get("launched_by"))
    playbook = await db.get_playbook(job["playbook_id"])
    if playbook:
        await _require_playbook_launch(request, playbook)
        await _require_job_permission(request, playbook, commit=True)
        await _require_input_scope(request, effective_input_schema(playbook)[0], _stored_params(job.get("parameters")))
    await _require_stored_secrets(request, job)
    session = _get_session(request)
    user = session["user"] if session else API_TOKEN_USER

    needs_approval = playbook_requires_approval(playbook)
    new_job_id = await queue_job_from_spec(
        job_clone_spec(job), dry_run=False, launched_by=user, approval_required=needs_approval
    )

    await _audit(
        "jobs",
        "job.rerun_live",
        user=user,
        detail=f"re-ran job {job_id} as live job {new_job_id}" + (" approval=pending" if needs_approval else ""),
        correlation_id=_corr_id(request),
    )
    return {"job_id": new_job_id, "status": launch_status(needs_approval), "rerun_from": job_id}


@router.patch("/api/jobs/{job_id}/priority")
@scoped("job")
async def update_job_priority_endpoint(job_id: int, body: dict, request: Request):
    """Change the priority of a queued job."""
    job = await _require_job(request, job_id, write=True)
    if job["status"] != "queued":
        raise HTTPException(400, "Can only change priority of queued jobs")
    await require_owner_or_admin(request, job.get("launched_by"))
    new_priority = body.get("priority")
    if new_priority is None or not isinstance(new_priority, int):
        raise HTTPException(400, "priority (int 0-4) required")

    ok = await db.update_job_priority(job_id, new_priority)
    if not ok:
        raise HTTPException(400, "Failed to update priority")

    session = _get_session(request)
    await _audit(
        "jobs",
        "job.priority_changed",
        user=session["user"] if session else "",
        detail=f"job {job_id} priority={new_priority}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "priority": max(0, min(4, new_priority))}


# ── WebSocket for live job streaming ─────────────────────────────────────────


async def _socket_access(ws: WebSocket, job_id: int) -> tuple[dict, bool] | None:
    """Authorize before accepting and again for each page of a remote stream."""
    session = await verify_ws_session(ws.cookies.get("session"), ws)
    if not session:
        return None
    user = await db.get_user_by_id(session["user_id"])
    if not user:
        return None
    features = await _get_user_features(user)
    admin = user.get("role") == "admin"
    if not admin and "jobs" not in features:
        return None
    job = await db.get_job(job_id)
    if not job or (not admin and job.get("launched_by") != session.get("user")):
        return None
    scope = await ws_scope(session)
    if not await job_visible(scope, job, session.get("user")):
        return None
    return job, await _reads_raw_output(admin or RAW_CONFIG_FEATURE in features, scope, job, session.get("user"))


async def _remote_stream(ws: WebSocket, job_id: int, job: dict, raw: bool) -> None:
    """Tail committed events independently of the lease sweeper and other viewers.

    All remote writers hold the parent row lock, so event ids are in commit
    order for this job. Read status *before* events to drain a terminal job.
    """
    cursor = None
    status = None
    masker = StreamRedactor()
    try:
        while True:
            limit = _WS_HISTORY_REPLAY_LIMIT if cursor is None else 128
            rows = await db.get_job_events(job_id, limit, after_id=cursor)
            replay = cursor is None
            cursor = cursor or 0
            async with asyncio.timeout(10):
                for event in rows:
                    cursor = event["id"]
                    host, message = event["host"], event["message"]
                    if raw:
                        masker.advance(host, message)
                    else:
                        message = masker.mask(host, message)
                    await ws.send_json({"level": event["level"], "message": message, "host": host,
                                        "timestamp": event["timestamp"]})
                caught_up = replay or len(rows) < limit
                if job["status"] not in _LIVE_JOB_STATUSES:
                    if caught_up:
                        await ws.send_json({"type": "job_complete", "job_id": job_id, "status": job["status"]})
                        await ws.close()
                        return
                elif job["status"] != status:
                    status = job["status"]
                    await ws.send_json({"type": "job_status", "job_id": job_id, "status": status})
            if caught_up:
                try:
                    await asyncio.wait_for(ws.receive_text(), 1)
                except TimeoutError:
                    pass
            access = await _socket_access(ws, job_id)
            if access is None:
                await ws.close(code=1008)
                return
            job, raw = access
    except WebSocketDisconnect:
        return
    except TimeoutError:
        await ws.close(code=1013)


@ws_router.websocket("/ws/jobs/{job_id}")
@scoped("job")
@limit_websocket(LIVE_STREAMS)
async def websocket_job(websocket: WebSocket, job_id: int):
    """
    Stream job events in real-time.

    1. Client connects to /ws/jobs/{job_id}
    2. Server immediately sends the job's recent events
    3. A job that has not finished gets {"type": "job_status"} with its
       current status, then new events as they arrive, and another
       ``job_status`` when it starts running
    4. Server sends {"type": "job_complete"} when done
    """
    access = await _socket_access(websocket, job_id)
    if access is None:
        await websocket.close(code=1008)
        return
    job, raw = access
    websocket.state.raw_job_output = raw

    def history(rows: list[dict]) -> list[dict]:
        return rows if raw else redact_log_events(rows)

    async def send_events(batch: list[dict]) -> None:
        for event in batch:
            await websocket.send_text(
                json.dumps(
                    {
                        "level": event["level"],
                        "message": event["message"],
                        "host": event["host"],
                        "timestamp": event["timestamp"],
                    }
                )
            )

    # rules: allow ws-accept-before-auth -- _socket_access above calls verify_ws_session first
    await websocket.accept()
    if job.get("remote_plan"):
        await _remote_stream(websocket, job_id, job, raw)
        return

    # Replay is capped to the most recent lines - a verbose multi-host job
    # can log tens of thousands, and replaying them one frame at a time
    # stalled the event loop on every page open. Full history:
    # GET /api/jobs/{id}/events.
    #
    # The replay and the subscription are one step: a job this process runs
    # has a live backlog, and the viewer copies it and subscribes under the
    # lock every broadcast takes, so each line is in the copy or reaches the
    # socket, never both. Frames that reach the socket while the replay is
    # sent are held (``_deliver``) and sent after it.
    subscribed = False
    try:
        async with _job_sockets_lock:
            backlog = _job_live_backlogs.get(job_id)
            if backlog is not None:
                replay = list(backlog)
                _subscribe_replaying(job_id, websocket)
                subscribed = True
        from_backlog = subscribed
        if not subscribed:
            stored = await db.get_job_events(job_id, limit=_WS_HISTORY_REPLAY_LIMIT)
            # Already finished: say so and close. A queued job is not
            # finished - it is waiting for a worker slot - so it subscribes
            # like a running one.
            if job["status"] not in _LIVE_JOB_STATUSES:
                await send_events(history(stored))
                await websocket.send_json({"type": "job_complete", "job_id": job_id, "status": job["status"]})
                await websocket.close()
                return
            # The queue may have picked the job during the read: its backlog
            # then holds every stored line as well as the lines broadcast
            # since, and replaces the rows just read.
            async with _job_sockets_lock:
                backlog = _job_live_backlogs.get(job_id)
                from_backlog = backlog is not None
                replay = list(backlog) if backlog is not None else stored
                _subscribe_replaying(job_id, websocket)
                subscribed = True
        await send_events(history(replay))

        latest = await db.get_job(job_id)
        live = latest is None or latest["status"] in _LIVE_JOB_STATUSES
        if not live and not from_backlog:
            # No backlog when subscribing: the job had not been picked yet,
            # or its stream had already ended. In the second case nothing
            # more reaches this socket, so send what was stored after the
            # rows replayed, then job_complete. The stored log is complete
            # once a job is finished (its lines are stored before the
            # status changes), so the held frames are dropped, not sent.
            last_id = max((int(e["id"]) for e in replay if e.get("id") is not None), default=0)
            fresh = history(await db.get_job_events(job_id, limit=_WS_HISTORY_REPLAY_LIMIT))
            missed = [e for e in fresh if e.get("id") is not None and int(e["id"]) > last_id]
            try:
                await send_events(missed)
                await websocket.send_json({"type": "job_complete", "job_id": job_id, "status": latest["status"]})
                await websocket.close()
            except Exception as exc:
                LOGGER.debug("job %s: WS client gone before late completion was sent: %s", job_id, exc)
            return
        # The job's stream reaches this socket until it ends. Subscribed to a
        # backlog, the stream had not ended yet, and its job_complete takes
        # the subscriber list in the same critical section, so that frame
        # reaches this socket (held or live) even when the status read above
        # is already final; no job_status is sent for a final status.
        if latest is not None and live:
            await websocket.send_json({"type": "job_status", "job_id": job_id, "status": latest["status"]})
        await _flush_replay(websocket)

        # Keep connection alive until client disconnects (120s idle timeout)
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=120)
            except TimeoutError:
                try:
                    await websocket.send_json({"type": "ping"})
                except Exception:
                    break
    except WebSocketDisconnect as exc:
        LOGGER.debug("job %s: WS client disconnected: %s", job_id, exc)
    finally:
        if subscribed:
            await _unsubscribe(job_id, websocket)
