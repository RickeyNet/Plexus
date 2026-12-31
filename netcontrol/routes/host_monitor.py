"""Read the local Ubuntu collector's report. Never run a host command here.

Also the posture shared with the Linux server agent (``server_agents``): the
report models, the package CVE check that Plexus makes from a reported
inventory, the posture alert conditions and the posture history samples.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from routes.db import server_agents as store

from netcontrol import server_agent_protocol as protocol
from netcontrol.integrations import os_cves
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.telemetry import configure_logging

router = APIRouter()
LOGGER = configure_logging("plexus.host_monitor")
_MAX_BYTES = 4 * 1024 * 1024
_STALE_AFTER = timedelta(hours=2)
_FILENAME = "report.json"
_SETTING = "host_monitor"
ALERT_TYPE = "host_monitor"
# A count a collector or an agent reports. Bounded: the alert pass and the
# posture history turn it into a float, and one report must not stop either.
Tally = Annotated[int, Field(ge=0, le=10_000_000)]


class PackageUpdate(BaseModel):
    name: str
    installed: str | None = None
    candidate: str


class Finding(BaseModel):
    id: str
    severity: str
    package: str | None = None
    installed: str | None = None
    fixed: str | None = None


class Container(BaseModel):
    id: str
    name: str
    image: str
    image_id: str
    state: str
    health: str | None
    restarts: Tally


class Check(BaseModel):
    # unavailable: the tool or data is missing; unsupported: not assessed on this distribution.
    status: Literal["ok", "unavailable", "error", "disabled", "unsupported"]


class UpdateCheck(Check):
    total: Tally | None = None
    packages: list[PackageUpdate] | None = Field(default=None, max_length=200)
    reboot_required: bool | None = None
    indexes_refreshed_at: AwareDatetime | None = None


class UfwCheck(Check):
    active: bool | None = None
    incoming: Literal["allow", "deny", "reject"] | None = None


class UnattendedCheck(Check):
    configured: bool | None = None


class CveCheck(Check):
    total: Tally | None = None
    counts: dict[str, Tally] | None = Field(default=None, max_length=16)
    findings: list[Finding] | None = Field(default=None, max_length=100)
    feed_fetched_at: AwareDatetime | None = None
    incomplete: Tally | None = None


PackageField = Annotated[str, StringConstraints(pattern=protocol.PACKAGE_FIELD)]


class PackagesCheck(Check):
    """The installed packages a collector reports (``netcontrol.integrations.os_cves``).

    dpkg rows are ``[name, version, source, source version]``, pacman rows
    ``[name, version]``. A Windows server reports its installed updates
    instead, one ``[KB number]`` a row (none is a list too), and Plexus
    judges them with the server's exact build. ``total`` is the number
    installed; more than the rows means the collector cut the list. The
    rows are never sent to the browser (``public``).
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    manager: Literal["dpkg", "pacman", "windows"] | None = None
    total: Tally | None = None
    rows: list[Annotated[list[PackageField], Field(min_length=1, max_length=4)]] | None = Field(
        default=None, max_length=protocol.MAX_PACKAGES
    )

    @model_validator(mode="after")
    def _rows_match_manager(self) -> PackagesCheck:
        if self.rows is not None:
            width = {"dpkg": 4, "pacman": 2, "windows": 1}.get(self.manager or "")
            if width is None or self.total is None or self.total < len(self.rows):
                raise ValueError("an inventory needs its manager and total")
            if any(len(row) != width for row in self.rows):
                raise ValueError("inventory rows do not match the package manager")
        return self

    def public(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True, exclude={"rows"})


class DockerCheck(Check):
    total: Tally | None = None
    containers: list[Container] | None = Field(default=None, max_length=200)


class ImageCheck(Check):
    total: Tally | None = None
    images: dict[str, CveCheck] | None = None


class Checks(BaseModel):
    updates: UpdateCheck | None = None
    ufw: UfwCheck | None = None
    unattended: UnattendedCheck | None = None
    # Sent by collectors that downloaded the feed themselves; newer reports get it from Plexus (``packages``).
    ubuntu_cves: CveCheck | None = None
    docker: DockerCheck | None = None
    image_cves: ImageCheck | None = None


class HostReport(BaseModel):
    schema_version: Literal[1]
    collected_at: AwareDatetime
    distro: str | None = None
    release: str
    codename: str
    kernel: str
    supported: bool
    checks: Checks
    packages: PackagesCheck | None = None


class HostStatus(BaseModel):
    status: Literal["not_configured", "missing", "invalid", "stale", "ok"]
    report: HostReport | None = None


# ── Package CVEs assessed by Plexus ──────────────────────────────────────────

_ASSESS_TTL = 600.0  # seconds; a new report or an expired answer asks the feed again
_assessed: dict[str, tuple[str, float, dict[str, Any]]] = {}


async def cve_check(
    subject: str,
    stamp: str,
    facts: dict[str, Any],
    packages: dict[str, Any] | None,
    rows: Callable[[], Awaitable[dict[str, Any] | None]],
    reported: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The package CVE check of one report, as a ``CveCheck`` dictionary.

    ``packages`` is the reported inventory (rows optional); ``rows`` loads
    the full inventory when the answer is not cached for this report
    (``subject``, ``stamp``). A report without an inventory is from a
    collector of an earlier release, which sent its own check (``reported``).
    """
    if packages is None:
        return reported or {"status": "unavailable"}
    if packages.get("status") != "ok":
        return {"status": "error" if packages.get("status") == "error" else "unavailable"}
    distro = str(facts.get("distro") or "")
    release, codename, kernel = (str(facts.get(key) or "") for key in ("release", "codename", "kernel"))
    try:
        await os_cves.want(distro, release, codename)
        cached = _assessed.get(subject)
        if cached and cached[0] == stamp and time.monotonic() - cached[1] < _ASSESS_TTL:
            return cached[2]
        inventory = packages if "rows" in packages else await rows()
        answer = await os_cves.assess(
            distro=distro, release=release, codename=codename, kernel=kernel, packages=inventory
        )
        result = CveCheck.model_validate(answer).model_dump(mode="json", exclude_none=True)
    except Exception as exc:  # noqa: BLE001 - an assessment that failed is an error reading, not a clean one
        LOGGER.warning("Package CVE assessment failed for %s (%s)", subject, type(exc).__name__)
        return {"status": "error"}
    _assessed[subject] = (stamp, time.monotonic(), result)
    return result


def forget_assessment(subject: str) -> None:
    _assessed.pop(subject, None)


# ── Posture alert conditions (agent and local report) ───────────────────────

Condition = tuple[str | None, float | None]
POSTURE_METRICS = ("server_cves_critical", "server_cves_high", "server_firewall", "server_defender")
ALERT_SEVERITY = {"server_cves_critical": "critical"}


def cve_conditions(check: dict[str, Any] | None) -> dict[str, Condition]:
    """Critical and high package CVEs. Only a completed assessment raises or
    clears; one Plexus does not make (unsupported, disabled) has nothing to
    watch; an unreadable, cut or stale-feed one (error) or one not made yet
    (unavailable) is unknown and never clears an open alert."""
    if check is None or check["status"] in ("error", "unavailable"):
        return {}
    result: dict[str, Condition] = {}
    counts = (check.get("counts") or {}) if check["status"] == "ok" else {}
    for metric, level in (("server_cves_critical", "critical"), ("server_cves_high", "high")):
        count = int(counts.get(level, 0))
        result[metric] = (f"{count} {level} package CVE(s) on the host", float(count)) if count else (None, None)
    return result


def firewall_condition(check: dict[str, Any] | None, backend: str = "") -> Condition | None:
    """An inactive firewall or one that allows incoming traffic by default.
    No firewall tool (unavailable) is nothing to watch; a failed read is unknown."""
    if check is None or check["status"] == "error":
        return None
    if check["status"] != "ok":
        return (None, None)
    if check.get("backend") == "windows":
        return _windows_firewall_condition(check)
    name = check.get("backend") or backend or "host"
    if check.get("active") is False:
        return (f"The {name} firewall is inactive", 1.0)
    if check.get("incoming") == "allow":
        return (f"The {name} firewall allows incoming traffic by default", 1.0)
    return (None, None)


def windows_firewall(check: dict[str, Any]) -> tuple[list[str], list[str], bool]:
    """A Windows report's profiles that are off, those that allow incoming
    traffic by default, and whether every reading that decides it is known.

    Only the profiles in use are judged: those a connected network has. All
    three are judged when no network is connected or that could not be read.
    A value the agent could not read is unknown, never on or blocked.
    """
    profiles = check.get("profiles") or []
    used = [profile for profile in profiles if profile.get("connected")]
    if not used or any(profile.get("connected") is None for profile in profiles):
        used = profiles
    off = [profile["name"] for profile in used if profile.get("enabled") is False]
    allow = [profile["name"] for profile in used if profile.get("inbound") == "allow"]
    known = len(profiles) == 3 and all(
        profile.get("enabled") is not None and profile.get("inbound") is not None for profile in used
    )
    return off, allow, known


def _windows_firewall_condition(check: dict[str, Any]) -> Condition | None:
    off, allow, known = windows_firewall(check)
    problems = []
    if off:
        problems.append(f"Windows Firewall is off for the {', '.join(off)} profile(s)")
    if allow:
        problems.append(f"Windows Firewall allows incoming traffic by default for the {', '.join(allow)} profile(s)")
    if problems:
        return ("; ".join(problems), float(len(set(off) | set(allow))))
    return (None, None) if known else None


def firewall_active(check: dict[str, Any] | None) -> bool | None:
    """Whether the firewall of a completed read is on; None when that is not known."""
    if not check or check["status"] != "ok":
        return None
    if check.get("backend") != "windows":
        return check.get("active")
    off, _, known = windows_firewall(check)
    return False if off else (True if known else None)


def defender_problems(check: dict[str, Any]) -> list[str] | None:
    """What is wrong with Microsoft Defender in a completed read; None when
    the read leaves that unknown. In passive mode another product protects
    the server, so Defender's own protection and definitions are not judged."""
    mode = check.get("mode")
    if mode == "off":
        return ["Microsoft Defender is not running"]
    if mode == "passive":
        return []
    if mode != "active":
        return None
    problems = []
    if check.get("antivirus_enabled") is False:
        problems.append("Microsoft Defender antivirus is off")
    if check.get("realtime_enabled") is False:
        problems.append("Microsoft Defender real-time protection is off")
    age = check.get("signature_age_days")
    if age is not None and age > protocol.DEFENDER_SIGNATURE_DAYS:
        problems.append(f"Microsoft Defender definitions are {age} days old")
    if problems:
        return problems
    unknown = age is None or check.get("antivirus_enabled") is None or check.get("realtime_enabled") is None
    return None if unknown else []


def defender_condition(check: dict[str, Any] | None) -> Condition | None:
    """Microsoft Defender off, without real-time protection or with old
    definitions. Not installed (unavailable) is nothing to watch; a report
    without the reading, a failed read or an unread value is unknown."""
    if check is None or check["status"] == "error":
        return None
    if check["status"] != "ok":
        return (None, None)
    problems = defender_problems(check)
    if problems is None:
        return None
    return ("; ".join(problems), float(len(problems))) if problems else (None, None)


def container_condition(docker: dict[str, Any] | None) -> Condition | None:
    """Unhealthy, dead or restarting containers; an incomplete list never clears."""
    if not docker or docker["status"] != "ok":
        return None
    containers = docker.get("containers") or []
    unhealthy = sum(
        c["state"] in ("dead", "restarting") or (c["state"] == "running" and c.get("health") == "unhealthy")
        for c in containers
    )
    if unhealthy:
        return (f"{unhealthy} Docker container(s) unhealthy, dead or restarting", float(unhealthy))
    return (None, None) if len(containers) == docker.get("total") else None


def posture_conditions(
    cves: dict[str, Any] | None, firewall: dict[str, Any] | None, defender: dict[str, Any] | None = None
) -> dict[str, Condition]:
    result = cve_conditions(cves)
    wall = firewall_condition(firewall)
    if wall is not None:
        result["server_firewall"] = wall
    antivirus = defender_condition(defender)
    if antivirus is not None:
        result["server_defender"] = antivirus
    return result


async def apply_conditions(
    host: dict[str, Any],
    alert_type: str,
    key: Callable[[str], str],
    conditions: dict[str, Condition],
    opened: set[str],
    thresholds: dict[str, float] | None = None,
) -> None:
    """Raise and resolve one subject's alerts on its inventory host
    (``host_id``, ``hostname``, ``group_id``): deduplicated by key, held while
    acknowledged, suppressible, resolved when the condition clears."""
    for metric, (message, value) in conditions.items():
        dedup = key(metric)
        if message is None:
            if dedup in opened:
                await db.resolve_monitoring_alerts(dedup)
        elif not await db.is_alert_suppressed(host["host_id"], metric, host.get("group_id")):
            await db.create_monitoring_alert(
                host["host_id"],
                None,
                alert_type,
                metric,
                message,
                severity=ALERT_SEVERITY.get(metric, "warning"),
                value=value,
                dedup_key=dedup,
                hostname=host.get("hostname") or "",
                hold_acknowledged=True,
                threshold=(thresholds or {}).get(metric),
            )


# ── Posture history ──────────────────────────────────────────────────────────

HISTORY_METRICS = (
    "server_cves_critical",
    "server_cves_high",
    "server_cves_medium",
    "server_cves_low",
    "server_updates_pending",
    "server_reboot_required",
    "server_firewall_active",
    "server_defender_protected",
    "server_defender_signature_age_days",
    "server_containers_running",
    "server_containers_stopped",
    "server_containers_unhealthy",
)


def posture_samples(
    source: str,
    *,
    cves: dict[str, Any] | None,
    updates: dict[str, Any] | None,
    firewall: dict[str, Any] | None,
    docker: dict[str, Any] | None,
    defender: dict[str, Any] | None = None,
) -> list[tuple[str, str, float]]:
    """One report's posture as metric samples (labelled with its source):
    only completed reads, so a failed read is a gap, not a zero."""
    values: dict[str, float] = {}
    if cves and cves["status"] == "ok":
        counts = cves.get("counts") or {}
        for level in ("critical", "high", "medium", "low"):
            values[f"server_cves_{level}"] = float(counts.get(level, 0))
    if updates and updates["status"] == "ok":
        if updates.get("total") is not None:
            values["server_updates_pending"] = float(updates["total"])
        if updates.get("reboot_required") is not None:
            values["server_reboot_required"] = float(bool(updates["reboot_required"]))
    active = firewall_active(firewall)
    if active is not None:
        values["server_firewall_active"] = float(active)
    if defender and defender["status"] == "ok":
        problems = defender_problems(defender)
        if problems is not None and defender.get("mode") != "passive":
            values["server_defender_protected"] = float(not problems)
        if defender.get("mode") == "active" and defender.get("signature_age_days") is not None:
            values["server_defender_signature_age_days"] = float(defender["signature_age_days"])
    if docker and docker["status"] == "ok" and len(docker.get("containers") or []) == docker.get("total"):
        containers = docker.get("containers") or []
        problem = container_condition(docker)
        values["server_containers_running"] = float(sum(c["state"] == "running" for c in containers))
        values["server_containers_stopped"] = float(sum(c["state"] in ("exited", "created") for c in containers))
        values["server_containers_unhealthy"] = (problem[1] if problem else None) or 0.0
    labels = json.dumps({"source": source}, separators=(",", ":"))
    return [(metric, labels, values[metric]) for metric in HISTORY_METRICS if metric in values]


# ── The local report ─────────────────────────────────────────────────────────


def read_report(directory: str) -> HostReport:
    root = Path(os.path.realpath(directory))
    path = root / os.path.basename(_FILENAME)
    if os.path.realpath(path) != str(path):
        raise ValueError("report must not be a link")
    # The directory is configured locally and mounted read-only in production.
    # Don't follow a symlink or block on a special file even if misconfigured.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            raise ValueError("invalid report file")
        payload = stream.read(_MAX_BYTES + 1)
    if len(payload) > _MAX_BYTES:
        raise ValueError("oversized report")
    return HostReport.model_validate_json(payload)


def read_status() -> HostStatus:
    directory = os.environ.get("APP_HOST_MONITOR_DIR")
    if not directory:
        return HostStatus(status="not_configured")
    try:
        report = read_report(directory)
    except FileNotFoundError:
        return HostStatus(status="missing")
    except OSError, ValueError, ValidationError:
        return HostStatus(status="invalid")
    now = datetime.now(UTC)
    if report.collected_at > now + timedelta(minutes=5):
        return HostStatus(status="invalid")
    return HostStatus(status="stale" if now - report.collected_at > _STALE_AFTER else "ok", report=report)


async def local_cves(report: HostReport) -> dict[str, Any] | None:
    """The report's package CVE check: Plexus's assessment of its inventory,
    or the check a collector of an earlier release made itself."""
    reported = (
        report.checks.ubuntu_cves.model_dump(mode="json", exclude_none=True) if report.checks.ubuntu_cves else None
    )
    if report.packages is None:
        return reported
    packages = report.packages.model_dump(mode="json", exclude_none=True)

    async def rows() -> dict[str, Any]:
        return packages

    facts = {"distro": report.distro or "ubuntu", **report.model_dump(include={"release", "codename", "kernel"})}
    return await cve_check("local", report.collected_at.isoformat(), facts, packages, rows, reported)


@router.get("/api/admin/host-monitor", response_model_exclude_none=True)
async def host_monitor(response: Response) -> HostStatus:
    response.headers["Cache-Control"] = "no-store"
    result = await asyncio.to_thread(read_status)
    report = result.report
    if report is not None and report.packages is not None:
        cves = await local_cves(report)
        checks = report.checks.model_copy(update={"ubuntu_cves": CveCheck.model_validate(cves)})
        # The browser gets the inventory's count, never its rows.
        packages = PackagesCheck.model_validate(report.packages.public())
        result = result.model_copy(
            update={"report": report.model_copy(update={"checks": checks, "packages": packages})}
        )
    return result


# ── Alerts and history of the local report ──────────────────────────────────


class HostMonitorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # The inventory host this Plexus server is: alerts and history are kept on it.
    host_id: Annotated[int, Field(ge=1)] | None = None


def _local_key(host_id: int, metric: str) -> str:
    return f"{host_id}:host-monitor:{metric}"


async def _settings() -> dict[str, Any]:
    stored = await db.get_auth_setting(_SETTING) or {}
    host_id = stored.get("host_id")
    host = await db.get_host(int(host_id)) if isinstance(host_id, int) else None
    return {"host_id": host["id"] if host else None, "hostname": host["hostname"] if host else None, "host": host}


@router.get("/api/admin/host-monitor/settings")
async def host_monitor_settings(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    settings = await _settings()
    return {"host_id": settings["host_id"], "hostname": settings["hostname"]}


@router.put("/api/admin/host-monitor/settings")
async def update_host_monitor_settings(body: HostMonitorSettings, request: Request) -> dict[str, Any]:
    if body.host_id is not None and not await db.get_host(body.host_id):
        raise HTTPException(404, "Inventory host not found")
    await db.set_auth_setting(_SETTING, {"host_id": body.host_id})
    # Alerts raised on a host this server no longer is are resolved now, not left open.
    for key in await db.list_open_monitoring_alert_keys(None, alert_type=ALERT_TYPE, include_held=True):
        if body.host_id is None or not key.startswith(f"{body.host_id}:host-monitor:"):
            await db.resolve_monitoring_alerts(key)
    await _audit(
        "monitoring",
        "host_monitor.settings",
        user=_session_user(request),
        detail=f"host_id={body.host_id}",
        correlation_id=_corr_id(request),
    )
    settings = await _settings()
    return {"host_id": settings["host_id"], "hostname": settings["hostname"]}


_REPORT_PROBLEM = {
    "missing": "The host collector has not written a report",
    "invalid": "The host collector report could not be read or validated",
    "stale": "The host collector report is more than two hours old",
}


def local_conditions(status: HostStatus, cves: dict[str, Any] | None) -> dict[str, Condition]:
    """The local report's conditions: the report itself, then (from a current
    report only) package CVEs, UFW and Docker containers."""
    result: dict[str, Condition] = {"host_monitor_report": (_REPORT_PROBLEM.get(status.status), None)}
    report = status.report
    if status.status != "ok" or report is None or not report.supported:
        return result
    checks = report.checks.model_dump(mode="json", exclude_none=True)
    result.update(cve_conditions(cves))
    firewall = firewall_condition(checks.get("ufw"), "ufw")
    if firewall is not None:
        result["server_firewall"] = firewall
    containers = container_condition(checks.get("docker"))
    if containers is not None:
        result["server_container"] = containers
    return result


async def evaluate_host_monitor() -> None:
    """Alerts and history of the local report, on the inventory host the
    settings name. Without that host, or with collection not configured,
    nothing is kept and every open alert of the report is resolved."""
    opened = set(await db.list_open_monitoring_alert_keys(None, alert_type=ALERT_TYPE, include_held=True))
    host = (await _settings())["host"]
    status = await asyncio.to_thread(read_status) if host else HostStatus(status="not_configured")
    if host is None or status.status == "not_configured":
        for key in opened:
            await db.resolve_monitoring_alerts(key)
        return
    host_id = int(host["id"])
    for key in opened - {
        _local_key(host_id, metric) for metric in (*POSTURE_METRICS, "host_monitor_report", "server_container")
    }:
        await db.resolve_monitoring_alerts(key, notify=False)  # raised on a host this server no longer is
    report = status.report
    cves = await local_cves(report) if report is not None and status.status == "ok" else None
    await apply_conditions(
        {"host_id": host_id, "hostname": host.get("hostname"), "group_id": host.get("group_id")},
        ALERT_TYPE,
        lambda metric: _local_key(host_id, metric),
        local_conditions(status, cves),
        opened,
    )
    if report is not None and status.status == "ok" and report.supported:
        checks = report.checks.model_dump(mode="json", exclude_none=True)
        samples = posture_samples(
            "host_monitor",
            cves=cves,
            updates=checks.get("updates"),
            firewall=checks.get("ufw"),
            docker=checks.get("docker"),
        )
        await store.record_posture_history(host_id, report.collected_at.isoformat(), samples)
