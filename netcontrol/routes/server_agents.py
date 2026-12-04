"""Enroll Linux agents and receive one-way, host-scoped reports over HTTPS."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from typing import Annotated, Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from routes.db import server_agents as store

from netcontrol import server_agent_protocol as protocol
from netcontrol.integrations.traffic import parse_time
from netcontrol.mcp.auth import extract_bearer, generate_token, hash_token
from netcontrol.object_scope import scope_exempt, scoped
from netcontrol.routes.host_monitor import Check, CveCheck, DockerCheck, UnattendedCheck, UpdateCheck
from netcontrol.routes.shared import _audit, _corr_id, _session_user, read_bounded_body
from netcontrol.telemetry import configure_logging

admin_router = APIRouter(prefix="/api/admin/server-agents")
agent_router = APIRouter()
LOGGER = configure_logging("plexus.server_agents")
_TOKEN = re.compile(re.escape(protocol.TOKEN_PREFIX) + r"[A-Za-z0-9_-]{43}")
# Prevent a scheduled read racing a revocation in this process. Nothing here
# blocks ingest; an accepted check-in is reflected by the next evaluation.
_evaluating = asyncio.Lock()
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
Text = Annotated[str, Field(min_length=1, max_length=200)]
Count = Annotated[int, Field(ge=0, le=10_000)]
_METRICS = ("server_agent_offline", "server_disk_percent", "server_service", "server_container", "server_storage")
_STRICT = ConfigDict(extra="forbid", strict=True)


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[1]
    distro: Text


class MdArray(BaseModel):
    model_config = _STRICT
    name: Text
    state: Literal["active", "broken", "inactive"]
    read_only: bool
    level: Text | None = None
    devices: Count | None = None
    working: Count | None = None
    failed: Count
    spares: Count
    sync: Literal["resync", "recovery", "reshape", "check", "delayed", "pending"] | None = None
    progress: Percent | None = None


class MdCheck(Check):
    model_config = _STRICT
    total: Count | None = None
    arrays: list[MdArray] | None = Field(default=None, max_length=protocol.MAX_ARRAYS)


class ZfsPool(BaseModel):
    model_config = _STRICT
    name: Text
    health: Literal["ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "REMOVED", "UNAVAIL"]


class ZfsCheck(Check):
    model_config = _STRICT
    total: Count | None = None
    pools: list[ZfsPool] | None = Field(default=None, max_length=protocol.MAX_ARRAYS)


class Storage(BaseModel):
    model_config = _STRICT
    md: MdCheck
    zfs: ZfsCheck


class SmartDisk(BaseModel):
    model_config = _STRICT
    name: Text
    health: Literal["passed", "failing", "unknown"]


class SmartCheck(Check):
    model_config = _STRICT
    total: Count | None = None
    disks: list[SmartDisk] | None = Field(default=None, max_length=protocol.MAX_DISKS)


class HealthReport(Report):
    kind: Literal["health"]
    release: Text
    kernel: Text
    cpu_percent: Percent | None
    memory_percent: Percent | None
    mounts: dict[Text, Percent | None] = Field(max_length=protocol.MAX_MOUNTS)
    services: dict[Text, Text] = Field(max_length=protocol.MAX_UNITS)
    docker: DockerCheck
    storage: Storage | None = None  # agents before storage readings omit it


class Firewall(Check):
    backend: Literal["ufw", "firewalld", "nftables"] | None = None
    active: bool | None = None
    incoming: Literal["deny", "reject", "allow"] | None = None
    default_zone: Text | None = None
    active_zones: list[Text] | None = Field(default=None, max_length=32)
    input_policies: list[Text] | None = Field(default=None, max_length=8)


class ServerCves(CveCheck):
    advisory_total: int | None = None
    advisories: list[Text] | None = Field(default=None, max_length=100)
    image: Text | None = None


class ImagesCheck(Check):
    total: int | None = None
    images: dict[Text, ServerCves] | None = Field(default=None, max_length=12)


class PostureReport(Report):
    kind: Literal["posture"]
    source: Literal["canonical", "dnf", "arch", "debian"] | None = None
    updates: UpdateCheck
    cves: ServerCves
    firewall: Firewall
    unattended: UnattendedCheck | None = None
    image_cves: ImagesCheck | None = None
    smart: SmartCheck | None = None


_BODY = TypeAdapter(Annotated[HealthReport | PostureReport, Field(discriminator="kind")])


def metric_rows(report: HealthReport) -> list[tuple[str, str, float]]:
    rows = []
    for metric, value in (("server_cpu_percent", report.cpu_percent), ("server_memory_percent", report.memory_percent)):
        if value is not None:
            rows.append((metric, "{}", value))
    for mount, value in report.mounts.items():
        if value is not None:
            rows.append(("server_disk_percent", json.dumps({"mount": mount}, separators=(",", ":")), value))
    return rows


def _denied() -> HTTPException:
    return HTTPException(401, "Invalid server agent credential", headers={"WWW-Authenticate": "Bearer"})


@agent_router.post(protocol.REPORT_PATH, status_code=204)
@scope_exempt("A dedicated agent credential determines the only host that can receive the report")
async def receive_report(request: Request) -> Response:
    # Use ASGI's scheme (uvicorn only trusts configured proxy peers), not a
    # client-supplied X-Forwarded-Proto header.
    if request.url.scheme != "https":
        raise HTTPException(403, "Server agent reports require HTTPS")
    token = extract_bearer(request.headers.get("authorization", ""))
    if not _TOKEN.fullmatch(token):
        raise _denied()
    digest = hash_token(token)
    if not await store.authenticated(digest):
        raise _denied()
    raw = await read_bounded_body(request, protocol.MAX_REPORT_BYTES)
    if raw is None:
        raise HTTPException(413, "Server agent report is too large")
    try:
        report = _BODY.validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "Invalid server agent report") from None
    samples = metric_rows(report) if isinstance(report, HealthReport) else []
    if not await store.ingest(digest, report.model_dump(mode="json", exclude_none=True), samples):
        if not await store.authenticated(digest):
            raise _denied()
        raise HTTPException(429, "Reports arrived too quickly")
    return Response(status_code=204)


@admin_router.get("")
@scoped("admin")
async def list_agents(response: Response, after: int = Query(0, ge=0)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    rows = await store.summary(101, after)
    return {"agents": rows[:100], "next": rows[99]["host_id"] if len(rows) > 100 else None}


@admin_router.get("/{host_id}")
@scoped("admin")
async def agent_detail(host_id: int, response: Response) -> dict:
    row = await store.detail(host_id)
    if row is None:
        raise HTTPException(404, "Server agent not enrolled")
    response.headers["Cache-Control"] = "no-store"
    return row


async def _audit_action(request: Request, host_id: int, action: str) -> None:
    await _audit(
        "monitoring",
        f"server_agent.{action}",
        user=_session_user(request),
        detail=f"host_id={host_id}",
        correlation_id=_corr_id(request),
    )


@admin_router.post("/{host_id}", status_code=201)
@scoped("admin")
async def enroll_agent(host_id: int, request: Request, response: Response) -> dict:
    if not await db.get_host(host_id):
        raise HTTPException(404, "Inventory host not found")
    token, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    if not await store.enroll(host_id, digest):
        raise HTTPException(409, "Host already has a server agent")
    await _audit_action(request, host_id, "enrolled")
    response.headers["Cache-Control"] = "no-store"
    return {"host_id": host_id, "token": token}


@admin_router.post("/{host_id}/token")
@scoped("admin")
async def rotate_agent(host_id: int, request: Request, response: Response) -> dict:
    token, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    if not await store.rotate(host_id, digest):
        raise HTTPException(404, "Server agent not enrolled")
    await _audit_action(request, host_id, "rotated")
    response.headers["Cache-Control"] = "no-store"
    return {"host_id": host_id, "token": token}


def _alert_key(host_id: int, metric: str) -> str:
    return f"{host_id}:linux-agent:{metric}"


@admin_router.delete("/{host_id}", status_code=204)
@scoped("admin")
async def revoke_agent(host_id: int, request: Request) -> Response:
    async with _evaluating:
        if not await store.revoke(host_id):
            raise HTTPException(404, "Server agent not enrolled")
        for metric in _METRICS:
            await db.resolve_monitoring_alerts(_alert_key(host_id, metric))
    await _audit_action(request, host_id, "revoked")
    return Response(status_code=204)


def conditions(row: dict, now: datetime) -> dict[str, tuple[str | None, float | None]]:
    """Each observed target's problem and optional value; absent means unknown."""
    seen = parse_time(row["last_seen_at"])
    started = seen or parse_time(row["enrolled_at"])
    if started is not None and (now - started).total_seconds() >= protocol.OFFLINE_SECONDS:
        return {"server_agent_offline": ("No Linux agent heartbeat for at least 5 minutes", None)}
    result: dict[str, tuple[str | None, float | None]] = {}
    if seen is None or not row.get("health"):
        return result
    result["server_agent_offline"] = (None, None)
    health = row["health"]
    mounts = list(health["mounts"].values())
    full = max((value for value in mounts if value is not None), default=0)
    if full >= protocol.DISK_WARNING:
        result["server_disk_percent"] = (f"A monitored filesystem is {full:g}% full", full)
    elif all(value is not None for value in mounts):
        result["server_disk_percent"] = (None, None)
    services = list(health["services"].values())
    stopped = sum(value in ("inactive", "failed", "missing") for value in services)
    if stopped:
        result["server_service"] = (f"{stopped} required systemd service(s) stopped or missing", float(stopped))
    elif all(value == "active" for value in services):
        result["server_service"] = (None, None)
    docker = health["docker"]
    if docker["status"] == "ok":
        containers = docker.get("containers") or []
        unhealthy = sum(
            c["state"] in ("dead", "restarting") or (c["state"] == "running" and c.get("health") == "unhealthy")
            for c in containers
        )
        if unhealthy:
            result["server_container"] = (
                f"{unhealthy} Docker container(s) unhealthy, dead or restarting",
                float(unhealthy),
            )
        elif len(containers) == docker.get("total"):
            result["server_container"] = (None, None)
    posture_at = parse_time(row.get("posture_at"))
    fresh = posture_at is not None and (now - posture_at).total_seconds() < protocol.POSTURE_STALE_SECONDS
    storage = _storage(health.get("storage"), row.get("smart") if fresh else None)
    if storage is not None:
        result["server_storage"] = storage
    return result


def _storage(storage: dict | None, smart: dict | None) -> tuple[str | None, float | None] | None:
    """md/ZFS from the last heartbeat and SMART from a fresh posture report.

    A missing tool (unavailable) means there is nothing of that kind to watch;
    an absent or failed read is unknown and never clears an open alert.
    """
    md, zfs = (storage or {}).get("md"), (storage or {}).get("zfs")
    known = all(check is not None and check["status"] != "error" for check in (md, zfs, smart))
    problems: list[tuple[int, str]] = []
    if md and md["status"] == "ok":
        arrays = md.get("arrays") or []
        bad = sum(
            a["state"] != "active"
            or a["failed"] > 0
            or a.get("working", a.get("devices", 0)) < a.get("devices", 0)  # stored without None fields
            for a in arrays
        )
        problems.append((bad, f"{bad} md array(s) degraded, failed or inactive"))
    if zfs and zfs["status"] == "ok":
        bad = sum(pool["health"] != "ONLINE" for pool in zfs.get("pools") or [])
        problems.append((bad, f"{bad} ZFS pool(s) not ONLINE"))
    if smart and smart["status"] == "ok":
        bad = sum(disk["health"] == "failing" for disk in smart.get("disks") or [])
        problems.append((bad, f"{bad} disk(s) failing SMART health"))
    found = [(count, text) for count, text in problems if count]
    if found:
        return "; ".join(text for _, text in found), float(sum(count for count, _ in found))
    return (None, None) if known else None


async def evaluate_agents() -> None:
    open_keys = await db.list_open_monitoring_alert_keys(None, alert_type="server_agent", include_held=True)
    opened = set(open_keys)
    after = 0
    while rows := await store.evaluation_rows(after):
        for row in rows:
            host = row["host_id"]
            actions = [
                (_alert_key(host, metric), metric, message, value)
                for metric, (message, value) in conditions(row, datetime.now(UTC)).items()
                if message is not None or _alert_key(host, metric) in opened
            ]
            if not actions:
                continue
            async with _evaluating:
                if not await store.is_enrolled(host, row["enrolled_at"]):
                    continue
                for key, metric, message, value in actions:
                    if message is None:
                        await db.resolve_monitoring_alerts(key)
                    elif not await db.is_alert_suppressed(host, metric, row["group_id"]):
                        await db.create_monitoring_alert(
                            host,
                            None,
                            "server_agent",
                            metric,
                            message,
                            value=value,
                            dedup_key=key,
                            hostname=row["hostname"],
                            hold_acknowledged=True,
                            threshold=protocol.DISK_WARNING if metric == "server_disk_percent" else None,
                        )
        after = rows[-1]["host_id"]


async def server_agent_loop() -> None:
    while True:
        await asyncio.sleep(protocol.HEALTH_INTERVAL)
        try:
            await evaluate_agents()
        except Exception as exc:
            LOGGER.warning("Server agent evaluation failed (%s)", type(exc).__name__)
