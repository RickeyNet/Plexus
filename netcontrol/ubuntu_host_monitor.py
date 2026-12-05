#!/usr/bin/env python3
"""Host-side Ubuntu collector. Installed separately; never run by the web app.

It reports only the host's own state: Plexus downloads the vendor CVE feeds
and assesses the reported package inventory (docs/os-cve-feeds.md). The one
exception is the opt-in Trivy image scan, whose database Trivy refreshes.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess  # nosec B404 - fixed commands, no shell
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING or __package__:
    from netcontrol import server_agent_protocol as protocol
else:  # standalone install: the root-owned files live together
    import server_agent_protocol as protocol

_CHECK_ERRORS: tuple[type[Exception], ...] = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError)
STATE_DIR = Path("/var/lib/plexus-host-monitor")
RELEASES = {"22.04": "jammy", "24.04": "noble", "26.04": "resolute"}
CVE_ID = re.compile(r"CVE-[0-9]{4}-[0-9]{4,}")
CVE_LIMIT = 100
ROW_LIMIT = 200
IMAGE_LIMIT = 12
SEVERITIES = ("critical", "high", "medium", "low", "negligible", "unknown")
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
CONTAINER_ID = re.compile(r"[a-f0-9]{64}")
PACKAGE_FIELD = re.compile(protocol.PACKAGE_FIELD)
# Readers that need no privilege run as this account when the collector runs as root.
UNPRIVILEGED = "nobody"
LOG = logging.getLogger("plexus-host-monitor")
UTC = timezone.utc  # noqa: UP017 - Ubuntu 22.04 ships Python 3.10


def run(*args: str, timeout: int = 30, ok_codes: tuple[int, ...] = (0,), unprivileged: bool = False) -> str:
    # No login shell, inherited Docker context, SSH agent, or user-supplied arguments.
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LC_ALL": "C",
        "HOME": str(STATE_DIR),
    }
    drop: dict[str, Any] = {}
    if unprivileged and sys.platform != "win32" and os.geteuid() == 0:
        import pwd  # POSIX only

        account = pwd.getpwnam(UNPRIVILEGED)
        drop = {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}
        env["HOME"] = "/"
    result = subprocess.run(  # nosec B603 - command vectors built below, no shell
        args,
        check=False,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **drop,
    )
    if result.returncode not in ok_codes:
        result.check_returncode()
    return result.stdout


def check(reader: Callable, *args) -> dict:
    try:
        return {"status": "ok", **reader(*args)}
    except FileNotFoundError:
        return {"status": "unavailable"}
    except _CHECK_ERRORS as exc:
        # Never put scanner output, Docker metadata, or raw errors into the report/log.
        LOG.warning("%s did not complete (%s)", reader.__name__, type(exc).__name__)
        return {"status": "error"}


def updates(apt_lists: Path = Path("/var/lib/apt/lists"), run_dir: Path = Path("/run")) -> dict:
    reboot = (run_dir / "reboot-required").exists()
    if not any(apt_lists.glob("*_Packages*")):
        return {"status": "unavailable", "reboot_required": reboot}
    stamp = apt_lists.parent / "periodic" / "update-success-stamp"
    output = run("apt-get", "-s", "--with-new-pkgs", "upgrade", timeout=120, unprivileged=True)
    # Only Inst entries with an installed version are upgrades (new dependencies aren't).
    matches = re.findall(r"^Inst (\S+) \[([^\]]+)\] \((\S+)", output, re.MULTILINE)
    return {
        "total": len(matches),
        "packages": [{"name": name, "installed": old, "candidate": new} for name, old, new in matches[:ROW_LIMIT]],
        "reboot_required": reboot,
        "indexes_refreshed_at": datetime.fromtimestamp(stamp.stat().st_mtime, UTC).isoformat()
        if stamp.is_file()
        else None,
    }


def ufw() -> dict:
    output = run("ufw", "status", "verbose")
    state = re.search(r"^Status: (active|inactive)$", output, re.MULTILINE)
    if state is None:
        raise ValueError("unrecognized UFW status")
    incoming = re.search(r"^Default: (deny|reject|allow) \(incoming\)", output, re.MULTILINE)
    return {"active": state[1] == "active", "incoming": incoming[1] if incoming else None}


def unattended() -> dict:
    output = run("apt-config", "shell", "upgrades", "APT::Periodic::Unattended-Upgrade", unprivileged=True)
    value = re.fullmatch(r"upgrades='([0-9]+)'", output.strip())
    return {"configured": int(value[1]) > 0 if value else False}


def severity(value: str) -> str:
    label = value.strip().lower()
    return label if label in SEVERITIES else "unknown"


def findings(rows: Iterable[dict]) -> dict:
    ordered = sorted(rows, key=lambda row: (SEVERITIES.index(row["severity"]), row["id"], row.get("package", "")))
    return {
        "total": len(ordered),
        "counts": dict(Counter(row["severity"] for row in ordered)),
        "findings": ordered[:CVE_LIMIT],
    }


def inventory(manager: str, rows: Iterable[tuple[str, ...]]) -> dict:
    """The installed packages as the server assesses them (netcontrol.integrations.os_cves)."""
    unique = sorted(set(rows))
    for row in unique:
        if not all(PACKAGE_FIELD.fullmatch(value) for value in row):
            raise ValueError("invalid package name or version")
    return {"manager": manager, "total": len(unique), "rows": [list(row) for row in unique[: protocol.MAX_PACKAGES]]}


def dpkg_packages() -> dict:
    """Installed binary packages with their source package and source version."""
    output = run(
        "dpkg-query",
        "--show",
        "--showformat=${db:Status-Status}\t${Package}\t${Version}\t${source:Package}\t${source:Version}\n",
        timeout=60,
        unprivileged=True,
    )
    rows = []
    for line in output.splitlines():
        status, *fields = line.split("\t")
        if status == "installed":
            if len(fields) != 4:
                raise ValueError("unrecognized dpkg-query output")
            rows.append(tuple(fields))
    return inventory("dpkg", rows)


def pacman_packages() -> dict:
    """Installed native (repository) packages; foreign ones such as AUR builds are not in Arch's data."""
    rows = []
    for line in run("pacman", "-Qn", timeout=60, unprivileged=True).splitlines():
        fields = tuple(line.split())
        if len(fields) != 2:
            raise ValueError("unrecognized pacman output")
        rows.append(fields)
    return inventory("pacman", rows)


def docker(*args: str) -> str:
    return run("docker", "--host", "unix:///var/run/docker.sock", *args)


def containers() -> dict:
    ids = docker("container", "ls", "--all", "--quiet", "--no-trunc").splitlines()
    if not all(CONTAINER_ID.fullmatch(value) for value in ids):
        raise ValueError("invalid container id")
    rows = []
    if ids:
        template = (
            "[{{json .Id}},{{json .Name}},{{json .Config.Image}},{{json .Image}},"
            '{{json .State.Status}},{{with index .State "Health"}}{{json .Status}}{{else}}null{{end}},'
            "{{json .RestartCount}}]"
        )
        # Ask Docker to project allowlisted fields, not full inspect (which contains env secrets).
        for line in docker("container", "inspect", "--format", template, *ids[:ROW_LIMIT]).splitlines():
            cid, name, image, image_id, state, health, restarts = json.loads(line)
            rows.append(
                {
                    "id": cid,
                    "name": name.lstrip("/"),
                    "image": image,
                    "image_id": image_id,
                    "state": state,
                    "health": health,
                    "restarts": restarts,
                }
            )
    return {"total": len(ids), "containers": sorted(rows, key=lambda row: row["name"])}


def image_cves(image_id: str, cache: Path) -> dict:
    if not IMAGE_ID.fullmatch(image_id):
        raise ValueError("invalid image id")
    report = json.loads(
        run(
            "trivy",
            "image",
            "--image-src",
            "docker",
            "--scanners",
            "vuln",
            "--quiet",
            "--skip-version-check",
            "--disable-telemetry",
            "--offline-scan",
            "--format",
            "json",
            "--cache-dir",
            str(cache / "trivy"),
            "--timeout",
            "45s",
            image_id,
            timeout=50,
        )
    )
    if not isinstance(report, dict) or report.get("SchemaVersion") != 2:
        raise ValueError("unrecognized Trivy report")
    results = [
        row
        for row in report.get("Results", []) or []
        if isinstance(row, dict) and row.get("Class") in ("os-pkgs", "lang-pkgs")
    ]
    if not results:
        return {"status": "unavailable"}
    rows: dict[tuple[str, str, str, str | None], dict] = {}
    for result in results:
        for row in result.get("Vulnerabilities", []) or []:
            cve = row["VulnerabilityID"]
            if not CVE_ID.fullmatch(cve):
                continue
            package, installed, fixed = row["PkgName"], row["InstalledVersion"], row.get("FixedVersion") or None
            item = {
                "id": cve,
                "package": package,
                "installed": installed,
                "fixed": fixed,
                "severity": severity(row["Severity"]),
            }
            key = (cve, package, installed, fixed)
            if key not in rows or SEVERITIES.index(item["severity"]) < SEVERITIES.index(rows[key]["severity"]):
                rows[key] = item
    return findings(rows.values())


def collect(cache: Path, scan_images: bool) -> dict:
    os_info = platform.freedesktop_os_release()
    release, codename = os_info.get("VERSION_ID", ""), os_info.get("VERSION_CODENAME", "")
    supported = os_info.get("ID") == "ubuntu" and bool(codename) and RELEASES.get(release) == codename
    report: dict[str, Any] = {
        "schema_version": 1,
        "distro": (os_info.get("ID") or "unknown")[:200],
        "release": release,
        "codename": codename,
        "kernel": platform.release(),
        "supported": supported,
        "checks": {},
    }
    if supported:
        docker_report = check(containers)
        image_report: dict = {"status": "disabled"}
        if scan_images:
            if docker_report["status"] != "ok" or shutil.which("trivy") is None:
                image_report = {"status": "unavailable"}
            else:
                images = sorted({row["image_id"] for row in docker_report["containers"]})
                image_report = {
                    "status": "ok",
                    "total": len(images),
                    "images": {image: check(image_cves, image, cache) for image in images[:IMAGE_LIMIT]},
                }
        report["checks"] = {
            "updates": check(updates),
            "ufw": check(ufw),
            "unattended": check(unattended),
            "docker": docker_report,
            "image_cves": image_report,
        }
        report["packages"] = check(dpkg_packages)
    report["collected_at"] = datetime.now(UTC).isoformat()
    return report


def publish(directory: Path, report: dict) -> None:
    # The directory and its parent are root-owned; rename on the same filesystem
    # so the app never observes a partially written report.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
        path = Path(stream.name)
        try:
            json.dump(report, stream, separators=(",", ":"))
            stream.close()
            path.chmod(0o644)
            path.replace(directory / "report.json")
        finally:
            path.unlink(missing_ok=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    cache, directory = STATE_DIR / "cache", STATE_DIR / "report"
    cache.mkdir(mode=0o700, exist_ok=True)
    directory.mkdir(mode=0o755, exist_ok=True)
    directory.chmod(0o755)  # systemd's restrictive umask would otherwise mask the bind mount
    publish(directory, collect(cache, os.environ.get("PLEXUS_HOST_SCAN_IMAGES") == "1"))


if __name__ == "__main__":
    main()
