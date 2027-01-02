"""Remote polling agents: the admin API, the group / host assignment API and
the poller API (docs/remote-pollers.md).

Three routers, registered in ``app.py``:

* ``admin_router`` (admin only): list, create (the token is answered once),
  rename, enable / disable, rotate the token, delete.
* ``router`` (``inventory`` feature, object scope): the pollers' names for
  the group and host forms, and which poller polls a group or a host. Reads
  follow the group / host scope; a change is admin only, since it decides
  which machine receives the group's SNMP credentials.
* ``poller_router``: ``/api/poller/v1/*``, authenticated by a poller token
  and nothing else (no session, no API token; ``app.py`` lists the paths
  with the webhook receivers: no session, no CSRF, rate limited on their own
  per-address budget). It answers only over HTTPS (``X-Forwarded-Proto``
  behind a reverse proxy, as for the session cookie's scheme) unless
  ``PLEXUS_POLLER_ALLOW_HTTP`` is set for a lab. A disabled or deleted
  poller is refused at once (401).

A poller's results are processed as a central poll's
(``monitoring._process_poll_result``, then the host down evaluation) after
``remote_poller_protocol.clean_result`` rebuilt each one. A poller can
write polls only for its own hosts (those it polls now, after failover, and
its assigned hosts that failed over: a late post after a gap); results for
any other host are refused, counted and logged. Every result of a host
in a POST is stored, oldest first, under its read time (the results the
agent buffered while central was unreachable fill the gap: rates,
availability transitions and metric samples are timed by the poller's
reads); only the newest is evaluated for alerts. A result older than
``STALE_AFTER_INTERVALS`` of the host's poll intervals, or not newer than
the host's newest stored poll, is dropped (``stale``). The host down
evaluation runs at most once per poll interval
(``monitoring.evaluate_host_reachability_if_due``).

Probes and path tests (migration 0215): the work lists the enabled ones a
poller runs now (``remote_pollers.CheckPlan``: its own, and those of the
pollers it is the active backup of), an application probe with its
credential. Their results are stored through ``synthetic_probes.record_check``
and ``path_tests.record_run``, as central checks; one for a check the
poller does not run (nor is assigned), or not newer than the check's last
stored one, is refused and counted. Relayed syslog messages, SNMP traps and
flow exports are taken only from the addresses of the poller's hosts
(``_relay_sources``) and handled as central's UDP receivers handle theirs.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from datetime import UTC, datetime
from typing import Any, Literal

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
from netcontrol import (
    custom_oids,
    device_definitions,
    path_tests as path_engine,
    remote_jobs,
    remote_pollers,
    synthetic_probes as probe_engine,
)
from netcontrol.job_worker import CONTRACT, EVENT_LIMIT, JOB_PATH, LINE_LIMIT
from netcontrol.listener_sources import canonical_address
from netcontrol.managed_targets import split_by_confirmation
from netcontrol.mcp.auth import extract_bearer, generate_token, hash_token
from netcontrol.object_scope import require_group, require_host, scope_exempt, scoped
from netcontrol.remote_poller_protocol import (
    ALLOW_HTTP_ENV,
    FLOW_TYPES,
    MAX_BUFFER_PER_HOST,
    MAX_CHECK_RESULTS_PER_BATCH,
    MAX_CLOCK_AHEAD_SECONDS,
    MAX_EVENTS_PER_BATCH,
    MAX_FLOW_RECORDS_PER_BATCH,
    MAX_RESULTS_BODY_BYTES,
    MAX_RESULTS_PER_BATCH,
    PROTOCOL_VERSION,
    RESULTS_PATH,
    TOKEN_PREFIX,
    VERSION_HEADER,
    WORK_PATH,
    InvalidResult,
    clean_agent_report,
    clean_event,
    clean_flow_record,
    clean_probe_result,
    clean_result,
    clean_trace,
    clean_version,
    extra_result_keys,
    read_time,
    truthy,
    work_settings,
)
from netcontrol.routes import (
    flow_collector,
    metrics_engine,
    path_tests as path_routes,
    synthetic_probes as probe_routes,
)
from netcontrol.routes.metrics_engine import _parse_db_time, poll_read_time, resolve_oids_for_device
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _session_user,
    admin_session,
    connection_is_https,
    read_bounded_body,
)
from netcontrol.routes.snmp import _resolve_snmp_secrets
from netcontrol.service_status import parse_utc
from netcontrol.telemetry import configure_logging, redact_value

router = APIRouter()
admin_router = APIRouter()
poller_router = APIRouter()
LOGGER = configure_logging("plexus.remote_pollers")

NAME_MAX = 100
DESCRIPTION_MAX = 500
# A result older than this many poll intervals of its host (at least
# STALE_MIN_SECONDS) is not stored: room for every result an agent buffers
# per host (``MAX_BUFFER_PER_HOST``), and one interval of delivery.
STALE_AFTER_INTERVALS = MAX_BUFFER_PER_HOST + 1
STALE_MIN_SECONDS = 600.0
# The SNMP settings a poller receives (enable_inferred_topology and the
# like are central's).
_SNMP_KEYS = ("enabled", "version", "community", "port", "timeout_seconds", "retries", "v3", "_secret_error")
_POLLER_NOT_FOUND = "Remote poller not found"
_AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


# ── Models ───────────────────────────────────────────────────────────────────


FailoverPolicy = Literal["central", "poller", "none"]


class PollerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    description: str = Field(default="", max_length=DESCRIPTION_MAX)
    failover_policy: FailoverPolicy = "central"
    backup_poller_id: int | None = None


class PollerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX)
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)
    enabled: bool | None = None
    # Both or neither: the policy (``poller`` needs ``backup_poller_id``).
    failover_policy: FailoverPolicy | None = None
    backup_poller_id: int | None = None


class GroupPollerUpdate(BaseModel):
    poller_id: int | None = None


class HostPollerUpdate(BaseModel):
    mode: Literal["inherit", "central", "poller"] = "inherit"
    poller_id: int | None = None


# ── Helpers ──────────────────────────────────────────────────────────────────


def _new_token() -> tuple[str, str, str]:
    """``(token, its hash, display prefix)``: the token generator of the MCP
    tokens with the poller prefix."""
    plaintext, digest, _prefix = generate_token(TOKEN_PREFIX)
    return plaintext, digest, plaintext[: len(TOKEN_PREFIX) + 6]


def _public(row: dict, state_name: str, host_count: int, failover: dict | None = None) -> dict:
    """A poller row as the admin API answers it (never the token hash).
    ``failover``: where its hosts are polled while it is failed
    (``remote_pollers.failover_info``), else None."""
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "enabled": row["enabled"],
        "job_peer": row.get("job_peer", ""),
        "job_generation": row.get("job_generation", 0),
        "job_groups": json.loads(row.get("job_groups", "[]")),
        "job_secrets": json.loads(row.get("job_secrets", "[]")),
        "jobs_ready": bool(row.get("job_peer") and row.get("job_fresh") and row.get("job_contract") == CONTRACT),
        "state": state_name,
        "token_prefix": row["token_prefix"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "token_rotated_at": row["token_rotated_at"],
        "last_seen_at": row["last_seen_at"],
        "agent_version": row["agent_version"],
        "last_address": row["last_address"],
        "last_counts": row["last_counts"],
        "last_error": row["last_error"],
        "host_count": host_count,
        "failover_policy": row["failover_policy"],
        "backup_poller_id": row["backup_poller_id"],
        "failover": failover,
    }


async def _failovers(now: float) -> dict[int, dict]:
    """``{failed poller id: failover_info}`` of the pollers failed over now."""
    _groups, _own, pollers = await db.get_poller_assignment_rows()
    routes = remote_pollers.failover_routes(
        pollers, now, remote_pollers.offline_after_seconds(), remote_pollers.interval_seconds()
    )
    return {pid: remote_pollers.failover_info(to, pollers) for pid, to in routes.items()}


async def _host_counts() -> dict[int, int]:
    """Hosts assigned to each poller, enabled or not."""
    hosts = split_by_confirmation(await db.get_all_hosts())[0]
    groups, own, pollers = await db.get_poller_assignment_rows()
    counts: dict[int, int] = {}
    for poller_id in remote_pollers.effective_pollers(hosts, groups, own, pollers).values():
        counts[poller_id] = counts.get(poller_id, 0) + 1
    return counts


async def _poller_payload(row: dict) -> dict:
    counts = await _host_counts()
    now = time.time()
    state_name = remote_pollers.poller_state(row, now, remote_pollers.offline_after_seconds())
    return _public(row, state_name, counts.get(row["id"], 0), (await _failovers(now)).get(row["id"]))


async def _require_poller(poller_id: int) -> dict:
    row = await db.get_remote_poller(poller_id)
    if row is None:
        raise HTTPException(status_code=404, detail=_POLLER_NOT_FOUND)
    return row


async def _check_name(name: str, exclude_id: int | None = None) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Name is required")
    if await db.remote_poller_name_taken(cleaned, exclude_id):
        raise HTTPException(status_code=409, detail=f"A remote poller named '{cleaned}' exists already")
    return cleaned


async def _check_poller_id(poller_id: int | None) -> None:
    if poller_id is not None and await db.get_remote_poller(poller_id) is None:
        raise HTTPException(status_code=400, detail=_POLLER_NOT_FOUND)


async def _check_failover(policy: str, backup_id: int | None, self_id: int | None = None) -> tuple[str, int | None]:
    """``(policy, backup poller id or None)`` to store: the ``poller``
    policy needs a backup that exists and is not the poller itself; the
    others keep no backup."""
    if policy != remote_pollers.FAILOVER_POLLER:
        return policy, None
    if backup_id is None:
        raise HTTPException(status_code=400, detail="Choose a backup poller")
    if self_id is not None and backup_id == self_id:
        raise HTTPException(status_code=400, detail="A poller cannot be its own backup")
    await _check_poller_id(backup_id)
    return policy, backup_id


def _failover_detail(policy: str, backup_id: int | None) -> str:
    return f"failover=poller:{backup_id}" if policy == remote_pollers.FAILOVER_POLLER else f"failover={policy}"


# ── Admin API ────────────────────────────────────────────────────────────────


@admin_router.get("/api/admin/remote-pollers")
@scoped("admin")
async def list_pollers() -> dict:
    """Every poller with its state (online, offline, disabled, never), how
    many hosts it is assigned, its failover policy and, while it is failed
    over, where its hosts are polled."""
    rows = await db.list_remote_pollers()
    counts = await _host_counts()
    now = time.time()
    threshold = remote_pollers.offline_after_seconds()
    failovers = await _failovers(now)
    return {
        "pollers": [
            _public(r, remote_pollers.poller_state(r, now, threshold), counts.get(r["id"], 0), failovers.get(r["id"]))
            for r in rows
        ],
        "offline_after_seconds": threshold,
        "allow_http": truthy(os.getenv(ALLOW_HTTP_ENV)),
    }


class JobPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    generation: int = Field(ge=0)
    peer: str = Field(pattern=r"^([a-f0-9]{64})?$")
    groups: list[int] = Field(default_factory=list, max_length=100)
    secrets: list[int] = Field(default_factory=list, max_length=100)


@admin_router.put("/api/admin/remote-pollers/{poller_id}/jobs")
@scoped("admin")
async def job_policy(poller_id: int, body: JobPolicy, request: Request):
    session = await admin_session(request)
    if session.get("auth_mode") == "token":
        raise HTTPException(403, "A signed-in administrator must verify the job key.")
    await _require_poller(poller_id)
    if not body.peer and (body.groups or body.secrets):
        raise HTTPException(422, "Remove grants when disabling jobs.")
    for gid in body.groups:
        if not await db.get_access_group(gid):
            raise HTTPException(404, "Access group not found")
    for sid in body.secrets:
        if not await db.get_secret_variable(sid):
            raise HTTPException(404, "Secret not found")
    if not await db.set_job_policy(poller_id, body.generation, body.peer, body.groups, body.secrets):
        raise HTTPException(409, "Poller disabled or changed. Reload and review its identity.")
    await _audit("jobs", "poller.jobs", user=session["user"], correlation_id=_corr_id(request),
                 detail=f"poller={poller_id} generation={body.generation + 1} peer={body.peer or 'off'} "
                        f"groups={body.groups} grants={body.secrets}")
    return {"ok": True}


class JobPin(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    address: str = Field(min_length=1, max_length=64)
    port: int = Field(ge=1, le=65535)
    fingerprint: str = Field(pattern=r"^(SHA256:[A-Za-z0-9+/]{43})?$")


@admin_router.get("/api/admin/remote-pollers/{poller_id}/job-devices")
@scoped("admin")
async def job_devices(poller_id: int):
    await _require_poller(poller_id)
    groups, overrides, _ = await db.get_poller_assignment_rows()
    # A split job needs verified keys for its central devices too.
    hosts = [h for h in await db.get_all_hosts()
             if overrides.get(h["id"], groups.get(h["group_id"])) in (poller_id, None)]
    pins = await db.job_pins([h["id"] for h in hosts])
    return [{"id": h["id"], "hostname": h["hostname"], "address": h["ip_address"],
             "central": overrides.get(h["id"], groups.get(h["group_id"])) is None,
             "pin": pins.get(h["id"])} for h in hosts]


@admin_router.put("/api/admin/hosts/{host_id}/job-key")
@scoped("host")
async def job_pin(host_id: int, body: JobPin, request: Request):
    session = await admin_session(request)
    if session.get("auth_mode") == "token":
        raise HTTPException(403, "A signed-in administrator must verify the device key.")
    host = await require_host(request, host_id, write=True)
    if body.address != host["ip_address"]:
        raise HTTPException(409, "Verify the current inventory address.")
    await db.set_job_pin(host_id, body.address, body.port, body.fingerprint)
    await _audit("jobs", "job.ssh_key", user=session["user"], correlation_id=_corr_id(request),
                 detail=f"host={host_id} port={body.port} fingerprint={body.fingerprint or 'revoked'}")
    return {"ok": True}


@admin_router.post("/api/admin/remote-pollers", status_code=201)
@scoped("admin")
async def create_poller(body: PollerCreate, request: Request) -> dict:
    """Register a poller; its token is in this answer and never again."""
    name = await _check_name(body.name)
    policy, backup_id = await _check_failover(body.failover_policy, body.backup_poller_id)
    token, digest, prefix = _new_token()
    poller_id = await db.create_remote_poller(
        name,
        body.description.strip(),
        digest,
        prefix,
        _session_user(request),
        failover_policy=policy,
        backup_poller_id=backup_id,
    )
    await _audit(
        "monitoring",
        "remote_poller.created",
        user=_session_user(request),
        detail=f"poller_id={poller_id} name={name} {_failover_detail(policy, backup_id)}",
        correlation_id=_corr_id(request),
    )
    return {"poller": await _poller_payload(await _require_poller(poller_id)), "token": token}


@admin_router.put("/api/admin/remote-pollers/{poller_id}")
@scoped("admin")
async def update_poller(poller_id: int, body: PollerUpdate, request: Request) -> dict:
    """Rename, describe, enable or disable a poller, or set its failover
    policy (``central``, ``poller`` with ``backup_poller_id``, ``none``). A
    disabled poller is refused at once and its hosts are polled centrally."""
    row = await _require_poller(poller_id)
    name = await _check_name(body.name, poller_id) if body.name is not None else None
    description = body.description.strip() if body.description is not None else None
    failover: tuple[str, int | None] | None = None
    if body.failover_policy is not None or body.backup_poller_id is not None:
        policy = body.failover_policy or remote_pollers.FAILOVER_POLLER
        failover = await _check_failover(policy, body.backup_poller_id, poller_id)
    await db.update_remote_poller(
        poller_id, name=name, description=description, enabled=body.enabled, failover=failover
    )
    if body.enabled is not None and body.enabled != row["enabled"]:
        await _audit(
            "monitoring",
            "remote_poller.enabled" if body.enabled else "remote_poller.disabled",
            user=_session_user(request),
            detail=f"poller_id={poller_id} name={name or row['name']}",
            correlation_id=_corr_id(request),
        )
        if not body.enabled:
            await remote_pollers.resolve_offline(poller_id)
    failover_changed = failover is not None and failover != (row["failover_policy"], row["backup_poller_id"])
    if (
        (name is not None and name != row["name"])
        or (description is not None and description != row["description"])
        or failover_changed
    ):
        detail = f"poller_id={poller_id} name={name or row['name']}"
        if failover is not None and failover_changed:
            detail += f" {_failover_detail(*failover)}"
        await _audit(
            "monitoring",
            "remote_poller.updated",
            user=_session_user(request),
            detail=detail,
            correlation_id=_corr_id(request),
        )
    return {"poller": await _poller_payload(await _require_poller(poller_id))}


@admin_router.post("/api/admin/remote-pollers/{poller_id}/token")
@scoped("admin")
async def rotate_poller_token(poller_id: int, request: Request) -> dict:
    """A new token for the poller; the old one stops working at once. The
    token is in this answer and never again."""
    row = await _require_poller(poller_id)
    token, digest, prefix = _new_token()
    await db.set_remote_poller_token(poller_id, digest, prefix)
    await _audit(
        "monitoring",
        "remote_poller.token_rotated",
        user=_session_user(request),
        detail=f"poller_id={poller_id} name={row['name']}",
        correlation_id=_corr_id(request),
    )
    return {"poller": await _poller_payload(await _require_poller(poller_id)), "token": token}


@admin_router.delete("/api/admin/remote-pollers/{poller_id}")
@scoped("admin")
async def delete_poller(poller_id: int, request: Request) -> dict:
    """Delete a poller and its assignments; its hosts are polled centrally."""
    row = await _require_poller(poller_id)
    await remote_pollers.resolve_offline(poller_id)
    await db.delete_remote_poller(poller_id)
    await _audit(
        "monitoring",
        "remote_poller.deleted",
        user=_session_user(request),
        detail=f"poller_id={poller_id} name={row['name']}",
        correlation_id=_corr_id(request),
    )
    return {"deleted": poller_id}


# ── Assignments (inventory) ──────────────────────────────────────────────────


@router.get("/api/remote-pollers")
@scope_exempt("the names of the remote pollers only, for the group and host forms")
async def poller_choices() -> list[dict]:
    """The pollers a group or host can be assigned to."""
    return [{"id": r["id"], "name": r["name"], "enabled": r["enabled"]} for r in await db.list_remote_pollers()]


@router.get("/api/inventory/{group_id}/poller")
@scoped("group")
async def get_group_poller(group_id: int, request: Request) -> dict:
    """The poller that polls the group's hosts (None: central)."""
    await require_group(request, group_id)
    groups, _own, _pollers = await db.get_poller_assignment_rows()
    return {"group_id": group_id, "poller_id": groups.get(group_id)}


@router.put("/api/inventory/{group_id}/poller")
@scoped("group")
async def set_group_poller(
    group_id: int, body: GroupPollerUpdate, request: Request, _admin: dict = Depends(admin_session)
) -> dict:
    """Assign the group to a poller (``null``: central). Admin only."""
    await require_group(request, group_id, write=True)
    await _check_poller_id(body.poller_id)
    groups, _own, _pollers = await db.get_poller_assignment_rows()
    if groups.get(group_id) != body.poller_id:
        await db.set_group_poller(group_id, body.poller_id)
        await _audit(
            "monitoring",
            "remote_poller.assignment",
            user=_session_user(request),
            detail=f"group_id={group_id} poller_id={body.poller_id if body.poller_id is not None else 'central'}",
            correlation_id=_corr_id(request),
        )
    return {"group_id": group_id, "poller_id": body.poller_id}


async def _host_poller_payload(host: dict) -> dict:
    groups, own, pollers = await db.get_poller_assignment_rows()
    host_id = int(host["id"])
    group_id = host.get("group_id")
    if host_id not in own:
        mode, poller_id = remote_pollers.MODE_INHERIT, None
    elif own[host_id] is None:
        mode, poller_id = remote_pollers.MODE_CENTRAL, None
    else:
        mode, poller_id = remote_pollers.MODE_POLLER, own[host_id]
    plan = remote_pollers.plan_pollers(
        [host],
        groups,
        own,
        pollers,
        time.time(),
        remote_pollers.offline_after_seconds(),
        remote_pollers.interval_seconds(),
    )
    route = plan.failover.get(host_id)
    return {
        "host_id": host_id,
        "mode": mode,
        "poller_id": poller_id,
        "group_poller_id": groups.get(int(group_id)) if group_id is not None else None,
        "effective_poller_id": plan.effective.get(host_id),
        # Its poller is failed: who polls it meanwhile (else None).
        "failover_from_poller_id": route[0] if route is not None else None,
    }


@router.get("/api/hosts/{host_id}/poller")
@scoped("host")
async def get_host_poller(host_id: int, request: Request) -> dict:
    """The host's own choice (``inherit``, ``central`` or ``poller``), its
    group's poller and the poller that polls it now (None: central)."""
    return await _host_poller_payload(await require_host(request, host_id))


@router.put("/api/hosts/{host_id}/poller")
@scoped("host")
async def set_host_poller(
    host_id: int, body: HostPollerUpdate, request: Request, _admin: dict = Depends(admin_session)
) -> dict:
    """Set the host's own choice. Admin only."""
    host = await require_host(request, host_id, write=True)
    if body.mode == remote_pollers.MODE_POLLER and body.poller_id is None:
        raise HTTPException(status_code=400, detail="Choose a remote poller")
    poller_id = body.poller_id if body.mode == remote_pollers.MODE_POLLER else None
    await _check_poller_id(poller_id)
    before = await _host_poller_payload(host)
    if (before["mode"], before["poller_id"]) != (body.mode, poller_id):
        await db.set_host_poller(host_id, body.mode, poller_id)
        await _audit(
            "monitoring",
            "remote_poller.assignment",
            user=_session_user(request),
            detail=f"host_id={host_id} mode={body.mode} poller_id={poller_id if poller_id is not None else '-'}",
            correlation_id=_corr_id(request),
        )
    return await _host_poller_payload(host)


# ── Poller API ───────────────────────────────────────────────────────────────


def _refuse(status: int, code: str, message: str) -> HTTPException:
    headers = _AUTH_HEADERS if status == 401 else None
    return HTTPException(status_code=status, detail={"code": code, "message": message}, headers=headers)


async def _authenticate(request: Request) -> dict:
    """The poller a request comes from: HTTPS (unless allowed for a lab),
    a bearer poller token whose hash matches an enabled poller. Nothing
    else authenticates here."""
    if not connection_is_https(request) and not truthy(os.getenv(ALLOW_HTTP_ENV)):
        raise _refuse(403, "https_required", "The poller API answers over HTTPS only")
    token = extract_bearer(request.headers.get("authorization", ""))
    if not token.startswith(TOKEN_PREFIX) or len(token) > 200:
        raise _refuse(401, "invalid_token", "Missing or invalid poller token")
    digest = hash_token(token)
    row = await db.get_remote_poller_by_token_hash(digest)
    if row is None or not secrets.compare_digest(str(row.get("token_hash") or ""), digest) or not row["enabled"]:
        raise _refuse(401, "invalid_token", "Missing or invalid poller token")
    return row


class JobLine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    level: Literal["info", "success", "warn", "sep"]
    message: str = Field(min_length=1, max_length=LINE_LIMIT, pattern=r"^[^\x00\r\n]+$")


class JobMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    contract: str = Field(max_length=100)
    action: Literal["pull", "claim", "renew", "progress", "success", "failed", "cancelled", "unknown",
                    "environment_ready", "environment_missing", "environment_mismatch", "runner_unavailable",
                    "relay_unavailable", "runner_refused"]
    environment_digest: str = Field(default="", pattern=r"^([a-f0-9]{64})?$")
    attempt: str = Field(pattern=r"^([a-f0-9]{48})?$")
    free: bool
    sequence: int = Field(default=0, ge=0, le=EVENT_LIMIT)
    codes: list[Literal["connecting", "connected", "configuring", "saving", "waiting", "gap",
                        "ansible_task", "ansible_ok"] | JobLine] = Field(
        default_factory=list, max_length=16)


_job_rates: dict[int, tuple[int, int]] = {}


@poller_router.post(JOB_PATH, include_in_schema=False)
async def poller_jobs(request: Request):
    identity = request.scope.get("plexus.job_peer")
    if request.scope.get("scheme") != "https" or not identity:
        raise HTTPException(403, "Verified client TLS required")
    peer = await _authenticate(request)
    if not peer["job_peer"] or not secrets.compare_digest(peer["job_peer"], identity):
        raise HTTPException(403, "Job access denied")
    second = int(time.monotonic())
    start, count = _job_rates.get(peer["id"], (second, 0))
    count = count + 1 if second == start else 1
    _job_rates[peer["id"]] = (second, count)
    if count > 8:
        raise HTTPException(429, "Too many job requests")
    raw = await read_bounded_body(request, 128 * 1024)
    if raw is None:
        raise HTTPException(413, "Job message too large")
    try:
        msg = JobMessage.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "Invalid job message") from None
    if not CONTRACT or msg.contract != CONTRACT or bool(msg.attempt) == (msg.action == "pull"):
        raise HTTPException(409, "Jobs unavailable. Check the protocol and upgrade the poller.")
    if (bool(msg.codes) != (msg.action == "progress") or (msg.codes and
            (not msg.sequence or msg.sequence + len(msg.codes) > EVENT_LIMIT + 1))
            or ((msg.action in ("pull", "claim", "renew", "environment_ready")
                 or msg.action in db.JOB_ENVIRONMENT_REFUSALS) and msg.sequence)
            or (msg.environment_digest and msg.action not in ("claim", "environment_ready"))):
        raise HTTPException(422, "Invalid progress sequence")
    try:
        response = await remote_jobs.exchange(peer, msg.action, msg.attempt, free=msg.free,
                                              environment_digest=msg.environment_digest,
                                              sequence=msg.sequence, codes=msg.model_dump()["codes"])
    except LookupError:
        await _audit("jobs", "poller.refused", detail=f"poller={peer['id']} action={msg.action}",
                     correlation_id=_corr_id(request))
        raise HTTPException(404, "Attempt not found") from None
    return JSONResponse(response, headers={"Cache-Control": "no-store"})


async def _check_in(request: Request, poller: dict, *, counts: dict | None = None, error: str | None = None) -> None:
    """Record the check-in and resolve the poller's offline alert."""
    address = (request.client.host if request.client else "")[:64]
    version = clean_version(request.headers.get(VERSION_HEADER))
    await db.record_remote_poller_check_in(
        poller["id"],
        address=address,
        agent_version=version or None,
        counts=counts,
        error=error,
        offline_after=remote_pollers.offline_after_seconds(),
    )
    await remote_pollers.resolve_offline(poller["id"])


async def _poller_targets(poller_id: int, *, own_failed_over: bool = False) -> list[tuple[dict, Any, dict]]:
    """The poll targets (``monitoring._build_poll_targets``) this poller polls
    now (after failover: a backup's include the hosts it took over, a failed
    poller's leave out its own). ``own_failed_over``: also the hosts assigned
    to it that failed over, whose late results are still accepted."""
    targets = await monitoring._build_poll_targets()
    plan = await remote_pollers.poller_plan(t[0] for t in targets)

    def mine(host_id: int) -> bool:
        if plan.effective.get(host_id) == poller_id:
            return True
        return own_failed_over and plan.assigned.get(host_id) == poller_id

    return [t for t in targets if mine(int(t[0]["id"]))]


@poller_router.get(WORK_PATH, include_in_schema=False)
async def poller_work(request: Request) -> JSONResponse:
    """The poller's hosts with what a poll needs: address, device type,
    effective interval and SNMP settings with their credentials (never an
    SSH credential), the collection settings, the OID map of each device
    type, the health plan of each device type that has a device definition
    with one (``health_tables``) and the hosts a manual poll asked for."""
    poller = await _authenticate(request)
    await _check_in(request, poller)
    config = state.MONITORING_CONFIG
    settings = work_settings(config, state.MONITORING_DEFAULTS)
    targets = await _poller_targets(poller["id"]) if settings.get("enabled") else []
    ids = {int(h["id"]) for h, _cred, _cfg in targets}
    poll_now = sorted(set(await db.take_remote_poller_poll_now(poller["id"])) & ids)
    oid_maps: dict[str, dict] = {}
    # Per device type, the ``health`` list of its device definition (readers
    # by name and declared state tables): an optional key an older agent
    # ignores, and one the agent checks with central's own validator.
    health_tables: dict[str, dict] = {}
    hosts: list[dict] = []
    for host, _cred, snmp_cfg in targets:
        device_type = str(host.get("device_type") or "cisco_ios")
        if device_type != "icmp_only" and device_type not in oid_maps:
            oid_maps[device_type] = {k: v for k, v in (await resolve_oids_for_device(device_type)).items() if v}
            definition = device_definitions.definition_for(device_type)
            plan = definition.health_work() if definition is not None else None
            if plan is not None:
                health_tables[device_type] = plan
        snmp = {"enabled": False}
        if snmp_cfg.get("enabled"):
            resolved = await _resolve_snmp_secrets(snmp_cfg)
            snmp = {key: resolved[key] for key in _SNMP_KEYS if key in resolved}
        hosts.append(
            {
                "id": int(host["id"]),
                "hostname": str(host.get("hostname") or ""),
                "ip_address": str(host.get("ip_address") or ""),
                "device_type": device_type,
                "fdm_api_enabled": bool(host.get("fdm_api_enabled")),
                "poll_interval_seconds": int(
                    host.get(monitoring._EFFECTIVE_INTERVAL_KEY) or settings["interval_seconds"]
                ),
                "snmp": snmp,
                # The custom OID entries that apply to the host (netcontrol/custom_oids.py).
                "custom_oids": [
                    entry.as_dict()
                    for entry in (
                        await custom_oids.entries_for_host(
                            device_type,
                            str((oid_maps.get(device_type) or {}).get("vendor") or ""),
                            int(host["id"]),
                            host.get("group_id") if isinstance(host.get("group_id"), int) else None,
                        )
                        if snmp_cfg.get("enabled") and device_type != "icmp_only"
                        else []
                    )
                ],
            }
        )
    probes, tests = await _work_checks(poller["id"]) if settings.get("enabled") else ([], [])
    body = {
        "protocol": PROTOCOL_VERSION,
        "poller": {"id": poller["id"], "name": poller["name"]},
        "settings": settings,
        "oid_maps": oid_maps,
        "health_tables": health_tables,
        "hosts": hosts,
        "poll_now": poll_now,
        "probes": probes,
        "path_tests": tests,
        "server_time": time.time(),
    }
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


async def _work_checks(poller_id: int) -> tuple[list[dict], list[dict]]:
    """The enabled probes and path tests this poller runs now, with what a
    check needs (an application probe: its credential in clear)."""
    runs = (await remote_pollers.check_plan()).run_by(poller_id)
    if not runs:
        return [], []
    probes: list[dict] = []
    for probe in await db.list_synthetic_probes(enabled_only=True):
        if probe.get("poller_id") not in runs:
            continue
        entry = {
            "id": int(probe["id"]),
            "name": str(probe.get("name") or ""),
            "probe_type": probe["probe_type"],
            "target": probe["target"],
            "port": probe.get("port"),
            "interval_seconds": int(probe["interval_seconds"]),
            "timeout_seconds": int(probe["timeout_seconds"]),
            "options": probe.get("options") or {},
        }
        if probe["probe_type"] == "app":
            try:
                entry["credential"] = probe_engine.probe_credential(probe)
            except RuntimeError:
                # Not decryptable here: the check reports it down at the site.
                entry["credential"] = ""
        probes.append(entry)
    tests = [
        {
            "id": int(test["id"]),
            "name": str(test.get("name") or ""),
            "target": test["target"],
            "protocol": test["protocol"],
            "port": test.get("port"),
            "max_hops": int(test["max_hops"]),
            "interval_seconds": int(test["interval_seconds"]),
        }
        for test in await db.list_path_tests()
        if test.get("enabled") and test.get("poller_id") in runs
    ]
    return probes, tests


def _stale_after(host: dict) -> float:
    interval = float(host.get(monitoring._EFFECTIVE_INTERVAL_KEY) or 0)
    return max(STALE_MIN_SECONDS, STALE_AFTER_INTERVALS * interval)


@poller_router.post(RESULTS_PATH, include_in_schema=False)
async def poller_results(request: Request) -> JSONResponse:
    """A batch of the poller's results, stored and evaluated as central
    polls of the same hosts. A POST with no result is a heartbeat."""
    poller = await _authenticate(request)
    raw = await read_bounded_body(request, MAX_RESULTS_BODY_BYTES)
    if raw is None:
        raise _refuse(413, "too_large", f"The body is larger than {MAX_RESULTS_BODY_BYTES} bytes")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise _refuse(415, "unsupported_media_type", "Send application/json")
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("results", []), list):
        raise _refuse(400, "bad_request", "The body must be an object with a results list")
    entries = payload.get("results") or []
    if len(entries) > MAX_RESULTS_PER_BATCH:
        raise _refuse(413, "too_many_results", f"Send at most {MAX_RESULTS_PER_BATCH} results per request")
    extras = {key: payload.get(key) or [] for key in ("probe_results", "path_runs", "events", "flows")}
    if any(not isinstance(value, list) for value in extras.values()):
        raise _refuse(400, "bad_request", "probe_results, path_runs, events and flows must be lists")
    if len(extras["probe_results"]) + len(extras["path_runs"]) > MAX_CHECK_RESULTS_PER_BATCH:
        raise _refuse(413, "too_many_results", f"Send at most {MAX_CHECK_RESULTS_PER_BATCH} check results per request")
    if len(extras["events"]) > MAX_EVENTS_PER_BATCH:
        raise _refuse(413, "too_many_events", f"Send at most {MAX_EVENTS_PER_BATCH} events per request")
    flow_count = sum(len(f.get("records") or []) if isinstance(f, dict) else 0 for f in extras["flows"])
    if flow_count > MAX_FLOW_RECORDS_PER_BATCH:
        raise _refuse(413, "too_many_flows", f"Send at most {MAX_FLOW_RECORDS_PER_BATCH} flow records per request")
    report = clean_agent_report(payload.get("agent"))
    outcome = await _store_results(poller, entries)
    if extras["probe_results"] or extras["path_runs"]:
        outcome.update(await _store_checks(poller, extras["probe_results"], extras["path_runs"]))
    if extras["events"] or extras["flows"]:
        outcome.update(await _store_relayed(poller, extras["events"], extras["flows"]))
    counts = {**report["counts"], **{f"central_{k}": v for k, v in outcome.items()}}
    await _check_in(request, poller, counts=counts, error=report["errors"][0] if report["errors"] else "")
    return JSONResponse(outcome)


async def _store_results(poller: dict, entries: list) -> dict[str, int]:
    """Check each entry and store every valid result of the poller's hosts
    as a central poll, oldest first, under its read time: the results an
    agent buffered while central was unreachable fill the gap (rates and
    availability worked out from the poller's times). Only the newest result
    of a host is evaluated for alerts. Returns the counts."""
    counts = {
        "accepted": 0,
        "rejected": 0,
        "invalid": 0,
        "superseded": 0,
        "stale": 0,
        "dropped_keys": 0,
        "alerts_created": 0,
    }
    if not entries:
        return counts
    mine = {int(h["id"]): h for h, _cred, _cfg in await _poller_targets(poller["id"], own_failed_over=True)}
    now = time.time()
    readings: dict[int, dict[float, Any]] = {}
    rejected: list[int] = []
    for entry in entries:
        host_id = entry.get("host_id") if isinstance(entry, dict) else None
        polled_at = entry.get("polled_at") if isinstance(entry, dict) else None
        if (
            isinstance(host_id, bool)
            or not isinstance(host_id, int)
            or isinstance(polled_at, bool)
            or not isinstance(polled_at, (int, float))
            or polled_at > now + MAX_CLOCK_AHEAD_SECONDS
        ):
            counts["invalid"] += 1
            continue
        if host_id not in mine:
            counts["rejected"] += 1
            rejected.append(host_id)
            continue
        host_readings = readings.setdefault(host_id, {})
        if float(polled_at) in host_readings:
            # The same poll sent twice in one request: the later copy is kept.
            counts["superseded"] += 1
        host_readings[float(polled_at)] = entry.get("result")
    if rejected:
        LOGGER.warning(
            "remote poller %s sent results for %d host(s) it does not poll: %s",
            poller["name"],
            len(rejected),
            ", ".join(str(h) for h in sorted(set(rejected))[:10]),
        )
    if not readings:
        return counts
    if not state.MONITORING_CONFIG.get("enabled"):
        counts["stale"] += sum(len(r) for r in readings.values())
        return counts
    alert_rules = await db.get_alert_rules(enabled_only=True)
    suppressions = await db.get_active_alert_suppressions()
    extra = extra_result_keys()
    stored_until = {
        host_id: parsed.timestamp()
        for host_id, (polled_at, _status) in (await db.get_last_poll_states(readings)).items()
        if (parsed := _parse_db_time(polled_at)) is not None
    }
    for host_id, host_readings in sorted(readings.items()):
        host = mine[host_id]
        batch: list[tuple[float, dict]] = []
        for polled_at, raw_result in host_readings.items():
            if now - polled_at > _stale_after(host):
                counts["stale"] += 1
                continue
            try:
                result, dropped = clean_result(host_id, raw_result, extra)
            except InvalidResult as exc:
                counts["invalid"] += 1
                LOGGER.warning("remote poller %s: result for host %s refused: %s", poller["name"], host_id, exc)
                continue
            counts["dropped_keys"] += dropped
            # A result from a poller without ``read_at``: its counters were
            # read at the entry's poll time.
            result.setdefault("read_at", read_time(polled_at, now))
            read_at = poll_read_time(result).timestamp()
            if read_at <= stored_until.get(host_id, float("-inf")):
                # Not newer than the host's newest stored poll (sent again
                # after a lost answer, or polled centrally since during a
                # failover): it cannot be put before it.
                counts["stale"] += 1
                continue
            batch.append((read_at, result))
        batch.sort(key=lambda item: item[0])
        restart: dict | None = None
        for index, (_read_at, result) in enumerate(batch):
            try:
                counts["alerts_created"] += await monitoring._process_poll_result(
                    host,
                    result,
                    alert_rules,
                    suppressions=suppressions,
                    backfill=True,
                    evaluate=index == len(batch) - 1,
                    earlier_restart=restart,
                )
                restart = result.get("restart") or restart
                counts["accepted"] += 1
            except Exception as exc:  # one host's persistence must not abort the batch
                counts["invalid"] += 1
                LOGGER.warning(
                    "remote poller %s: storing the result for host %s failed: %s",
                    poller["name"],
                    host_id,
                    redact_value(str(exc)),
                )
    if counts["accepted"]:
        # Over the whole fleet: at most once per poll interval (the
        # scheduled sweep runs it every interval too), not once per batch.
        try:
            counts["alerts_created"] += await monitoring.evaluate_host_reachability_if_due(suppressions)
        except Exception as exc:
            LOGGER.warning("remote poller %s: host down evaluation failed: %s", poller["name"], redact_value(str(exc)))
    return counts


# ── Probes, path tests and relayed events ────────────────────────────────────


def _check_stale(last: datetime | None, at: datetime, interval: float, now: float) -> bool:
    """A check result central cannot store: older than
    ``STALE_AFTER_INTERVALS`` intervals of its check (at least
    ``STALE_MIN_SECONDS``), or not newer than its last stored one."""
    if now - at.timestamp() > max(STALE_MIN_SECONDS, STALE_AFTER_INTERVALS * interval):
        return True
    # Whole seconds: a stored path test time is kept to the second.
    return last is not None and at.replace(microsecond=0) <= last.replace(microsecond=0)


def _entry_time(raw: Any, now: float) -> datetime | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw > now + MAX_CLOCK_AHEAD_SECONDS:
        return None
    try:
        return datetime.fromtimestamp(float(raw), UTC)
    except ValueError, OverflowError, OSError:
        return None


async def _store_checks(poller: dict, probe_entries: list, path_entries: list) -> dict[str, int]:
    """Store the probe checks and traceroutes of a poller as central's own,
    oldest first. A check this poller does not run now and is not assigned
    is refused (``checks_rejected``); one out of shape is ``checks_invalid``;
    one too old or not newer than the last stored one ``checks_stale``."""
    counts = {"checks_accepted": 0, "checks_rejected": 0, "checks_invalid": 0, "checks_stale": 0}
    if not state.MONITORING_CONFIG.get("enabled"):
        counts["checks_stale"] = len(probe_entries) + len(path_entries)
        return counts
    runs = (await remote_pollers.check_plan()).run_by(poller["id"]) | {int(poller["id"])}
    now = time.time()
    probes = {int(p["id"]): p for p in await db.list_synthetic_probes(enabled_only=True)}
    for entry in sorted(
        (e for e in probe_entries if isinstance(e, dict)), key=lambda e: _number_or_zero(e.get("checked_at"))
    ):
        probe_id = entry.get("probe_id")
        probe = probes.get(probe_id) if isinstance(probe_id, int) else None
        if probe is None or probe.get("poller_id") not in runs:
            counts["checks_rejected"] += 1
            continue
        checked_at = _entry_time(entry.get("checked_at"), now)
        try:
            if checked_at is None:
                raise InvalidResult("checked_at must be a time")
            result = clean_probe_result(entry.get("result"), app=probe["probe_type"] == "app")
        except InvalidResult as exc:
            counts["checks_invalid"] += 1
            LOGGER.warning("remote poller %s: probe %s result refused: %s", poller["name"], probe["id"], exc)
            continue
        last = parse_utc(probe.get("last_checked_at"))
        if _check_stale(last, checked_at, float(probe["interval_seconds"]), now):
            counts["checks_stale"] += 1
            continue
        try:
            await probe_routes.record_check(probe, result, checked_at)
            counts["checks_accepted"] += 1
            # The next result of this probe in the batch compares with this one.
            probe = await db.get_synthetic_probe(int(probe["id"])) or probe
            probes[int(probe["id"])] = probe
        except Exception as exc:  # noqa: BLE001 - one check must not abort the batch
            counts["checks_invalid"] += 1
            LOGGER.warning(
                "remote poller %s: storing probe %s failed: %s", poller["name"], probe["id"], redact_value(str(exc))
            )
    tests = {int(t["id"]): t for t in await db.list_path_tests() if t.get("enabled")}
    for entry in sorted(
        (e for e in path_entries if isinstance(e, dict)), key=lambda e: _number_or_zero(e.get("started_at"))
    ):
        test_id = entry.get("test_id")
        test = tests.get(test_id) if isinstance(test_id, int) else None
        if test is None or test.get("poller_id") not in runs:
            counts["checks_rejected"] += 1
            continue
        started = _entry_time(entry.get("started_at"), now)
        try:
            if started is None:
                raise InvalidResult("started_at must be a time")
            hops, reached, error = clean_trace(entry)
        except InvalidResult as exc:
            counts["checks_invalid"] += 1
            LOGGER.warning("remote poller %s: path test %s run refused: %s", poller["name"], test["id"], exc)
            continue
        if _check_stale(parse_utc(test.get("last_run_at")), started, float(test["interval_seconds"]), now):
            counts["checks_stale"] += 1
            continue
        try:
            await path_routes.record_run(test, started, path_engine.TraceResult(hops, reached, error))
            counts["checks_accepted"] += 1
            test = await db.get_path_test(int(test["id"])) or test
            tests[int(test["id"])] = test
        except Exception as exc:  # noqa: BLE001 - one run must not abort the batch
            counts["checks_invalid"] += 1
            LOGGER.warning(
                "remote poller %s: storing path test %s failed: %s", poller["name"], test["id"], redact_value(str(exc))
            )
    return counts


def _number_or_zero(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


async def _relay_sources(poller_id: int) -> dict[str, int]:
    """``{address: host id}`` of the hosts this poller polls (and its own
    failed-over ones): the only sources it may relay events and flows of."""
    sources: dict[str, int] = {}
    for host, _cred, _cfg in await _poller_targets(poller_id, own_failed_over=True):
        address = canonical_address(str(host.get("ip_address") or ""))
        if address:
            sources[address] = int(host["id"])
    return sources


async def _store_relayed(poller: dict, events: list, flows: list) -> dict[str, int]:
    """Hand the relayed syslog messages and traps to the receivers' handling
    and store the relayed flow records. One whose source is not one of the
    poller's hosts is refused (``relay_rejected``); one out of shape is
    ``relay_invalid``."""
    counts = {"events_accepted": 0, "flows_accepted": 0, "relay_rejected": 0, "relay_invalid": 0}
    sources = await _relay_sources(poller["id"])
    for raw in events:
        try:
            kind, source, datagram = clean_event(raw)
        except InvalidResult:
            counts["relay_invalid"] += 1
            continue
        if source not in sources:
            counts["relay_rejected"] += 1
            continue
        metrics_engine.ingest_relayed_event(kind, datagram, source)
        counts["events_accepted"] += 1
    exports: list[tuple[str, int | None, list[dict], int, int]] = []
    for raw in flows:
        exporter = canonical_address(str(raw.get("exporter") or "")) if isinstance(raw, dict) else ""
        if (
            not isinstance(raw, dict)
            or raw.get("flow_type") not in FLOW_TYPES
            or not isinstance(raw.get("records"), list)
        ):
            counts["relay_invalid"] += 1
            continue
        if exporter not in sources:
            counts["relay_rejected"] += 1
            continue
        try:
            records = [clean_flow_record(r, exporter, str(raw["flow_type"])) for r in raw["records"]]
        except InvalidResult:
            counts["relay_invalid"] += 1
            continue
        rate = raw.get("sampling_rate")
        datagrams = raw.get("packets")
        exports.append(
            (
                exporter,
                sources[exporter],
                records,
                int(rate) if isinstance(rate, int) and not isinstance(rate, bool) and 0 <= rate < 2**31 else 0,
                int(datagrams)
                if isinstance(datagrams, int) and not isinstance(datagrams, bool) and 0 < datagrams < 100_000
                else 1,
            )
        )
    if exports:
        try:
            counts["flows_accepted"] += await flow_collector.ingest_relayed_flows(exports)
        except Exception as exc:  # noqa: BLE001 - the poll results are stored already
            counts["relay_invalid"] += sum(len(e[2]) for e in exports)
            LOGGER.warning("remote poller %s: storing relayed flows failed: %s", poller["name"], redact_value(str(exc)))
    if counts["relay_rejected"]:
        LOGGER.warning(
            "remote poller %s relayed %d event(s) or flow export(s) from addresses it does not poll",
            poller["name"],
            counts["relay_rejected"],
        )
    return counts
