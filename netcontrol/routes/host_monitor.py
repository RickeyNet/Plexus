"""Read the local Ubuntu collector's report. Never run a host command here."""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

router = APIRouter()
_MAX_BYTES = 4 * 1024 * 1024
_STALE_AFTER = timedelta(hours=2)
_FILENAME = "report.json"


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
    restarts: int


class Check(BaseModel):
    # unavailable: the tool or data is missing; unsupported: not assessed on this distribution.
    status: Literal["ok", "unavailable", "error", "disabled", "unsupported"]


class UpdateCheck(Check):
    total: int | None = None
    packages: list[PackageUpdate] | None = Field(default=None, max_length=200)
    reboot_required: bool | None = None
    indexes_refreshed_at: AwareDatetime | None = None


class UfwCheck(Check):
    active: bool | None = None
    incoming: Literal["allow", "deny", "reject"] | None = None


class UnattendedCheck(Check):
    configured: bool | None = None


class CveCheck(Check):
    total: int | None = None
    counts: dict[str, int] | None = None
    findings: list[Finding] | None = Field(default=None, max_length=100)
    feed_fetched_at: AwareDatetime | None = None
    incomplete: int | None = None


class DockerCheck(Check):
    total: int | None = None
    containers: list[Container] | None = Field(default=None, max_length=200)


class ImageCheck(Check):
    total: int | None = None
    images: dict[str, CveCheck] | None = None


class Checks(BaseModel):
    updates: UpdateCheck | None = None
    ufw: UfwCheck | None = None
    unattended: UnattendedCheck | None = None
    ubuntu_cves: CveCheck | None = None
    docker: DockerCheck | None = None
    image_cves: ImageCheck | None = None


class HostReport(BaseModel):
    schema_version: Literal[1]
    collected_at: AwareDatetime
    release: str
    codename: str
    kernel: str
    supported: bool
    checks: Checks


class HostStatus(BaseModel):
    status: Literal["not_configured", "missing", "invalid", "stale", "ok"]
    report: HostReport | None = None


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


@router.get("/api/admin/host-monitor", response_model_exclude_none=True)
def host_monitor(response: Response) -> HostStatus:
    response.headers["Cache-Control"] = "no-store"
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
