"""Enroll server agents (Linux, Windows) and receive one-way, host-scoped reports over HTTPS."""

from __future__ import annotations

import asyncio
import functools
import io
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import routes.database as db
from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator, model_validator
from routes.db import hyperv as hyperv_store, server_agents as store

from netcontrol import server_agent_events, server_agent_protocol as protocol, syslog_rules
from netcontrol.integrations import os_cves
from netcontrol.integrations.hyperv import records as hyperv_records
from netcontrol.integrations.hyperv.report import VirtualizationReport
from netcontrol.integrations.traffic import parse_time
from netcontrol.mcp.auth import extract_bearer, generate_token, hash_token
from netcontrol.object_scope import scope_exempt, scoped
from netcontrol.routes import host_monitor as posture, hyperv_monitoring, hyperv_virtualization
from netcontrol.routes.host_monitor import (
    Check,
    CveCheck,
    DockerCheck,
    PackagesCheck,
    Tally,
    UnattendedCheck,
    UpdateCheck,
)
from netcontrol.routes.shared import _audit, _corr_id, _session_user, connection_is_https, read_bounded_body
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
_METRICS = (
    "server_agent_offline",
    "server_disk_percent",
    "server_service",
    "server_container",
    "server_storage",
    *posture.POSTURE_METRICS,
)
_STRICT = ConfigDict(extra="forbid", strict=True)
# A required service in one of these states is not doing its work. systemd sends
# inactive and failed, Windows inactive and paused; a service in between
# (starting, stopping) or unreadable is unknown and neither raises nor clears.
_STOPPED = frozenset({"inactive", "failed", "missing", "paused"})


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


class WindowsStorageItem(BaseModel):
    model_config = _STRICT
    name: Text
    health: Literal["healthy", "degraded", "failed", "unknown"]
    read_only: bool | None = None


class WindowsStorageRead(BaseModel):
    model_config = _STRICT
    status: Literal["ok"]
    total: Count
    healthy_count: Count | None = None
    items: list[WindowsStorageItem] = Field(max_length=protocol.MAX_ARRAYS)


class PhysicalDiskRead(WindowsStorageRead):
    items: list[WindowsStorageItem] = Field(max_length=protocol.MAX_DISKS)


class WindowsStorageError(BaseModel):
    model_config = _STRICT
    status: Literal["error"]


class WindowsStorage(BaseModel):
    model_config = _STRICT
    physical_disks: PhysicalDiskRead | WindowsStorageError
    pools: WindowsStorageRead | WindowsStorageError
    virtual_disks: WindowsStorageRead | WindowsStorageError


class Storage(BaseModel):
    model_config = _STRICT
    md: MdCheck
    zfs: ZfsCheck
    windows: WindowsStorage | None = None


class SmartDisk(BaseModel):
    model_config = _STRICT
    name: Text
    health: Literal["passed", "failing", "unknown"]


class SmartCheck(Check):
    model_config = _STRICT
    total: Count | None = None
    disks: list[SmartDisk] | None = Field(default=None, max_length=protocol.MAX_DISKS)


EventLog = Literal["System", "Application", "Security"]  # protocol.EVENT_LOGS
Record = Annotated[int, Field(ge=0, le=2**63 - 1)]


class WindowsEvent(BaseModel):
    """One event of a Windows log, as the agent read it."""

    model_config = _STRICT
    record: Record  # its number in the log; a cleared log starts again
    id: Annotated[int, Field(ge=0, le=65535)]
    level: Literal["critical", "error", "warning", "information", "verbose", "audit_success", "audit_failure"]
    provider: Text
    time: Annotated[str, Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")]
    message: Annotated[str, Field(max_length=protocol.MAX_EVENT_MESSAGE)]

    @field_validator("time")
    @classmethod
    def _is_a_time(cls, value: str) -> str:
        server_agent_events.event_time(value)
        return value


class EventLogRead(BaseModel):
    """The chosen events of one log since the agent's last accepted report."""

    model_config = _STRICT
    log: EventLog
    status: Literal["ok"]
    last: Record  # the record the agent read to; the next report starts after it
    dropped: Annotated[int, Field(ge=0, le=2**31 - 1)]  # chosen events past the limit, not sent
    items: list[WindowsEvent] = Field(max_length=protocol.MAX_EVENTS)

    @model_validator(mode="after")
    def _oldest_first_within_the_read(self) -> EventLogRead:
        records = [item.record for item in self.items]
        if records != sorted(set(records)) or (records and records[-1] > self.last):
            raise ValueError("events are sent oldest first, once each, up to the record read to")
        if self.dropped and len(records) < protocol.MAX_EVENTS:
            raise ValueError("events are left out only past the limit")
        return self


class EventLogError(BaseModel):
    model_config = _STRICT
    log: EventLog
    status: Literal["error"]  # the agent could not read the log; nothing was sent


class EventsCheck(BaseModel):
    """Windows log events; an agent sends them only when its configuration names some."""

    model_config = _STRICT
    logs: list[Annotated[EventLogRead | EventLogError, Field(discriminator="status")]] = Field(
        max_length=len(protocol.EVENT_LOGS)
    )

    @model_validator(mode="after")
    def _each_log_once(self) -> EventsCheck:
        if len({section.log for section in self.logs}) != len(self.logs):
            raise ValueError("a report names each log once")
        return self


class HealthReport(Report):
    kind: Literal["health"]
    release: Text
    kernel: Text
    cpu_percent: Percent | None
    memory_percent: Percent | None
    # Seconds since the server started; Windows agents send it, null when it could not be read.
    uptime_seconds: Annotated[int, Field(ge=0, le=2**40)] | None = None
    mounts: dict[Text, Percent | None] = Field(max_length=protocol.MAX_MOUNTS)
    services: dict[Text, Text] = Field(max_length=protocol.MAX_UNITS)
    docker: DockerCheck
    storage: Storage | None = None  # agents before storage readings omit it
    events: EventsCheck | None = None  # Windows agents told to send log events

    @model_validator(mode="after")
    def _only_windows_sends_events(self) -> HealthReport:
        if self.events is not None and self.distro != "windows":
            raise ValueError("only a Windows report has log events")
        return self


class FirewallProfile(BaseModel):
    """One Windows Firewall profile. None is a value the agent could not read."""

    model_config = _STRICT
    name: Literal["domain", "private", "public"]
    enabled: bool | None = None
    inbound: Literal["block", "allow"] | None = None
    connected: bool | None = None  # a connected network uses this profile


class Firewall(Check):
    backend: Literal["ufw", "firewalld", "nftables", "windows"] | None = None
    active: bool | None = None
    incoming: Literal["deny", "reject", "allow"] | None = None
    default_zone: Text | None = None
    active_zones: list[Text] | None = Field(default=None, max_length=32)
    input_policies: list[Text] | None = Field(default=None, max_length=8)
    profiles: list[FirewallProfile] | None = Field(default=None, max_length=3)

    @model_validator(mode="after")
    def _windows_sends_its_profiles(self) -> Firewall:
        # Plexus judges a Windows firewall from its three profiles alone, so a
        # completed read without them, or with a verdict of its own, is refused.
        windows = self.backend == "windows"
        if self.profiles is not None and not windows:
            raise ValueError("only a Windows report has firewall profiles")
        if windows and self.status == "ok":
            if {profile.name for profile in self.profiles or []} != {"domain", "private", "public"}:
                raise ValueError("a Windows firewall read names its three profiles once each")
            if self.active is not None or self.incoming is not None:
                raise ValueError("a Windows firewall read is judged from its profiles")
        return self


class DefenderCheck(Check):
    """Microsoft Defender on a Windows server. None is a value the agent could not read."""

    model_config = _STRICT
    # off: the antivirus service is not running; passive: another product is the active antivirus.
    mode: Literal["active", "passive", "off"] | None = None
    antivirus_enabled: bool | None = None
    realtime_enabled: bool | None = None
    signature_age_days: Annotated[int, Field(ge=0, le=100_000)] | None = None


class ServerCves(CveCheck):
    advisory_total: Tally | None = None
    advisories: list[Text] | None = Field(default=None, max_length=100)
    image: Text | None = None


class ImagesCheck(Check):
    total: Tally | None = None
    images: dict[Text, ServerCves] | None = Field(default=None, max_length=12)


OsField = Annotated[str, Field(max_length=200)]


class PostureReport(Report):
    kind: Literal["posture"]
    source: Literal["canonical", "dnf", "arch", "debian", "windows"] | None = None
    # os-release VERSION_ID and VERSION_CODENAME and the running kernel; earlier agents omit them.
    release: OsField | None = None
    codename: OsField | None = None
    kernel: OsField | None = None
    updates: UpdateCheck
    # Earlier agents assessed CVEs themselves; newer ones report packages (DNF hosts still send cves).
    cves: ServerCves | None = None
    packages: PackagesCheck | None = None
    firewall: Firewall
    unattended: UnattendedCheck | None = None
    image_cves: ImagesCheck | None = None
    smart: SmartCheck | None = None
    defender: DefenderCheck | None = None  # Windows agents only


_BODY = TypeAdapter(Annotated[HealthReport | PostureReport | VirtualizationReport, Field(discriminator="kind")])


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
    if not connection_is_https(request):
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
    if isinstance(report, VirtualizationReport):
        # Its own store and its own pace: it is no check-in and replaces no health or posture report.
        await _receive_virtualization(digest, report)
        return Response(status_code=204)
    samples = metric_rows(report) if isinstance(report, HealthReport) else []
    body = report.model_dump(mode="json", exclude_none=True)
    taken: list[tuple[int, str]] = []
    taker: store.EventTaker | None = None
    if isinstance(report, HealthReport) and report.events is not None:
        logs = body["events"]["logs"]
        # The stored report keeps the counts; the events themselves go to Monitoring > Events.
        body["events"] = server_agent_events.summary(body["events"])

        def take(host_id: int, cursor: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, str]]]:
            after, rows = server_agent_events.take(cursor, logs)
            taken.extend((host_id, text) for _severity, text in rows)
            return after, rows

        taker = take

    if not await store.ingest(digest, body, samples, taker, protocol.EVENT_TRANSPORT):
        if not await store.authenticated(digest):
            raise _denied()
        raise HTTPException(429, "Reports arrived too quickly")
    if taken:
        # Stored already: a rule failure costs an alert, never the events or the check-in.
        try:
            await syslog_rules.process_syslog_batch(taken)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Windows event rules failed for %d event(s) (%s)", len(taken), type(exc).__name__)
    if isinstance(report, PostureReport) and report.packages is not None:
        try:
            await os_cves.want(report.distro, report.release or "", report.codename or "")
        except Exception as exc:  # noqa: BLE001 - the report is stored; the feed is fetched on the next read
            LOGGER.warning("Package feed request failed (%s)", type(exc).__name__)
    return Response(status_code=204)


async def _receive_virtualization(digest: str, report: VirtualizationReport) -> None:
    """Store what a Hyper-V server reports of itself. The records follow in
    the next pass of ``server_agent_loop`` (``hyperv_monitoring.run_pass``), so a large
    report never keeps the agent waiting and one stored before a restart is
    still used after it."""
    body = report.model_dump(mode="json", exclude_none=True)
    uids, complete = hyperv_records.sighted(body["hyperv"])
    host_id = await hyperv_store.ingest(digest, body, uids, complete, protocol.VIRTUALIZATION_MIN_SECONDS)
    if host_id is None:
        if not await store.authenticated(digest):
            raise _denied()
        raise HTTPException(429, "Reports arrived too quickly")


async def agent_virtualization(host_id: int) -> dict[str, Any] | None:
    """What the host's latest virtualization report says, for its detail:
    when it came, whether the Hyper-V role is there and was read, the count
    of machines, the virtual switches, the virtual disks, the failover
    cluster and what the sync did with it. ``None``: the agent sent none."""
    row = await hyperv_store.summary(host_id)
    if row is None:
        return None
    return {
        "received_at": row["received_at"],
        "synced_at": row["synced_at"],
        **hyperv_records.detail(row["report"].get("hyperv") or {}),
        "sync": row["sync"],
    }


@admin_router.get("")
@scoped("admin")
async def list_agents(response: Response, after: int = Query(0, ge=0)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    rows = await store.summary(101, after)
    return {"agents": rows[:100], "next": rows[99]["host_id"] if len(rows) > 100 else None}


@admin_router.get("/windows/installer.zip", response_class=Response)
@scoped("admin")
def windows_installer() -> Response:
    """Ship only the matching release's scripts, never local settings or credentials."""
    directory = Path(__file__).resolve().parents[2] / "deploy" / "windows" / "server-agent"
    files = (
        "Install-PlexusServerAgent.ps1",
        "Uninstall-PlexusServerAgent.ps1",
        "Send-PlexusReport.ps1",
        "PlexusServerAgent.psd1",
        "PlexusServerAgent.psm1",
    )
    package = io.BytesIO()
    try:
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in files:
                archive.writestr(name, (directory / name).read_bytes())
    except OSError:
        LOGGER.exception("Cannot read the Windows server installer")
        raise HTTPException(503, "Windows installer unavailable in this installation") from None
    return Response(
        package.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="PlexusServerAgent.zip"', "Cache-Control": "no-store"},
    )


@admin_router.get("/{host_id}")
@scoped("admin")
async def agent_detail(
    host_id: int,
    response: Response,
    optional_enrollment: Annotated[bool, Header(alias="X-Optional-Enrollment")] = False,
) -> dict | None:
    response.headers["Cache-Control"] = "no-store"
    row = await store.detail(host_id)
    if row is None:
        if optional_enrollment:
            return None
        raise HTTPException(404, "Server agent not enrolled")
    if row.get("posture"):
        row["posture"]["cves"] = await agent_cves(host_id, row["posture_at"], row["posture"])
    row["virtualization"] = await agent_virtualization(host_id)
    return row


async def agent_cves(host_id: int, posture_at: Any, report: dict[str, Any]) -> dict[str, Any] | None:
    """The posture's package CVE check: Plexus's assessment of the reported
    inventory, or the check an agent of an earlier release (or a DNF host) sent."""
    # One stamp per report whichever reader asks: the list gives the time as text, the evaluation as a datetime.
    reported = parse_time(posture_at)
    return await posture.cve_check(
        f"agent:{host_id}",
        reported.replace(microsecond=0).isoformat() if reported else str(posture_at),
        report,
        report.get("packages"),
        lambda: store.packages(host_id),
        report.get("cves"),
    )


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
        posture.forget_assessment(f"agent:{host_id}")
    try:
        # Its Hyper-V report went with the enrollment: the machines it held are kept, offline.
        await hyperv_virtualization.retire_unreported_machines()
    except Exception as exc:  # noqa: BLE001 - the agent is revoked; the next sync retires them
        LOGGER.warning("Hyper-V machines of host %s were not retired (%s)", host_id, type(exc).__name__)
    # Its server and the machines no server holds now are no longer followed; their alerts close.
    await hyperv_monitoring.forget_removed()
    await _audit_action(request, host_id, "revoked")
    return Response(status_code=204)


def conditions(row: dict, now: datetime) -> dict[str, tuple[str | None, float | None]]:
    """Each observed target's problem and optional value; absent means unknown."""
    seen = parse_time(row["last_seen_at"])
    started = seen or parse_time(row["enrolled_at"])
    if started is not None and (now - started).total_seconds() >= protocol.OFFLINE_SECONDS:
        return {"server_agent_offline": ("No server agent heartbeat for at least 5 minutes", None)}
    result: dict[str, tuple[str | None, float | None]] = {}
    if seen is None or not row.get("health"):
        return result
    result["server_agent_offline"] = (None, None)
    health = row["health"]
    is_windows = health.get("distro") == "windows"
    mounts = list(health["mounts"].values())
    full = max((value for value in mounts if value is not None), default=0)
    if full >= protocol.DISK_WARNING:
        target = "volume" if is_windows else "filesystem"
        result["server_disk_percent"] = (f"A monitored {target} is {full:g}% full", full)
    elif all(value is not None for value in mounts):
        result["server_disk_percent"] = (None, None)
    services = list(health["services"].values())
    stopped = sum(value in _STOPPED for value in services)
    if stopped:
        result["server_service"] = (f"{stopped} required service(s) stopped or missing", float(stopped))
    elif all(value == "active" for value in services):
        result["server_service"] = (None, None)
    containers = posture.container_condition(health["docker"])
    if containers is not None:
        result["server_container"] = containers
    report = row.get("posture") if fresh_posture(row, now) else None
    if is_windows:
        storage = _windows_storage((health.get("storage") or {}).get("windows"))
    else:
        storage = _storage(health.get("storage"), (report or {}).get("smart"))
    if storage is not None:
        result["server_storage"] = storage
    if report is not None:
        # The package CVE check is the server's assessment (evaluate_agents puts it in the row).
        result.update(posture.posture_conditions(row.get("cves"), report.get("firewall"), report.get("defender")))
    return result


def fresh_posture(row: dict, now: datetime) -> bool:
    posture_at = parse_time(row.get("posture_at"))
    return posture_at is not None and (now - posture_at).total_seconds() < protocol.POSTURE_STALE_SECONDS


def _windows_storage(windows: dict | None) -> tuple[str | None, float | None] | None:
    """All three Windows checks travel in the heartbeat, independent of Linux SMART."""
    if not windows:  # older agents
        return None
    known = True
    problems = []
    for key, label in (("physical_disks", "physical disk"), ("pools", "storage pool"), ("virtual_disks", "virtual disk")):
        check = windows[key]
        if check["status"] != "ok":
            known = False
            continue
        items = check["items"]
        total = check["total"]
        limit = protocol.MAX_DISKS if key == "physical_disks" else protocol.MAX_ARRAYS
        # Older reports can vouch only for the items they list. Even with a
        # full-read count, require the expected detail and honour visible faults.
        if (
            len(items) != min(total, limit)
            or check.get("healthy_count", len(items)) != total
            or any(item["health"] == "unknown" for item in items)
        ):
            known = False
        for state in ("degraded", "failed"):
            count = sum(item["health"] == state for item in items)
            if count:
                problems.append((count, f"{count} {label}(s) {state}"))
    if problems:
        return "; ".join(text for _, text in problems), float(sum(count for count, _ in problems))
    return (None, None) if known else None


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


async def _evaluate_agent(row: dict, opened: set[str]) -> None:
    host = row["host_id"]
    now = datetime.now(UTC)
    report = row.get("posture") if fresh_posture(row, now) else None
    if report is not None:
        row["cves"] = await agent_cves(host, row["posture_at"], report)
    found = {
        metric: condition
        for metric, condition in conditions(row, now).items()
        if condition[0] is not None or _alert_key(host, metric) in opened
    }
    if found:
        async with _evaluating:
            if not await store.is_enrolled(host, row["enrolled_at"]):
                return
            await posture.apply_conditions(
                row,
                "server_agent",
                functools.partial(_alert_key, host),
                found,
                opened,
                {"server_disk_percent": protocol.DISK_WARNING},
            )
    if report is not None:
        samples = posture.posture_samples(
            "agent",
            cves=row.get("cves"),
            updates=report.get("updates"),
            firewall=report.get("firewall"),
            docker=(row.get("health") or {}).get("docker"),
            defender=report.get("defender"),
        )
        await store.record_posture_history(host, str(row["posture_at"]), samples)


async def evaluate_agents() -> None:
    open_keys = await db.list_open_monitoring_alert_keys(None, alert_type="server_agent", include_held=True)
    opened = set(open_keys)
    after = 0
    while rows := await store.evaluation_rows(after):
        for row in rows:
            try:
                await _evaluate_agent(row, opened)
            except Exception as exc:  # noqa: BLE001 - one agent's report must not end the pass for the others
                LOGGER.warning(
                    "Server agent evaluation failed for host %s (%s)", row.get("host_id"), type(exc).__name__
                )
        after = rows[-1]["host_id"]


async def evaluate_all() -> None:
    """One scheduled pass: the enrolled agents (Linux and Windows), then the local host report."""
    try:
        await evaluate_agents()
    finally:
        await posture.evaluate_host_monitor()


async def server_agent_loop() -> None:
    while True:
        await asyncio.sleep(protocol.HEALTH_INTERVAL)
        try:
            await evaluate_all()
        except Exception as exc:
            LOGGER.warning("Server agent evaluation failed (%s)", type(exc).__name__)
        try:
            # The sync of the reports that wait, then availability, values and alerts.
            await hyperv_monitoring.run_pass()
        except Exception as exc:
            LOGGER.warning("Hyper-V sync failed (%s)", type(exc).__name__)
