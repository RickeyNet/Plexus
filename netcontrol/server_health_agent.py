#!/usr/bin/env python3
"""Read-only, push-only host monitoring. Run on the monitored Linux server."""

from __future__ import annotations

import json
import logging
import os
import platform
import posixpath
import re
import shutil
import ssl
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

if TYPE_CHECKING or __package__:
    from netcontrol import server_agent_protocol as protocol, ubuntu_host_monitor as local
else:  # standalone install: the three root-owned files live together
    import server_agent_protocol as protocol
    import ubuntu_host_monitor as local

LOG = logging.getLogger("plexus-server-agent")
CONFIG = Path("/etc/plexus-server-agent.json")
CACHE = Path("/var/lib/plexus-server-agent")
UNIT = re.compile(r"[A-Za-z0-9_.@:-]{1,120}\.service")
PKG = re.compile(r"[A-Za-z0-9_+.@:-]+")
DNF_ADVISORY = re.compile(r"(?:RHSA|RLSA|FEDORA|FEDORA-EPEL)-[\w:.-]+")
ARCH_FEED = "https://security.archlinux.org/json"


def config(path: Path) -> dict:
    if path.stat().st_mode & 0o077:
        raise ValueError("config must be mode 0600")
    with path.open(encoding="utf-8") as stream:
        settings = json.load(stream)
    if not isinstance(settings, dict):
        raise ValueError("invalid config")
    origin = urlsplit(settings["server"])
    if (
        origin.scheme != "https"
        or not origin.hostname
        or origin.username is not None
        or origin.path not in ("", "/")
        or origin.query
        or origin.fragment
    ):
        raise ValueError("server must be an HTTPS origin")
    if not re.fullmatch(re.escape(protocol.TOKEN_PREFIX) + r"[\w-]{43}", settings["token"], re.ASCII):
        raise ValueError("invalid server agent token")
    units, mounts = settings.get("services", []), settings.get("mounts", ["/"])
    if (
        not isinstance(units, list)
        or len(units) > protocol.MAX_UNITS
        or not all(isinstance(value, str) and UNIT.fullmatch(value) for value in units)
    ):
        raise ValueError("invalid service list")
    if (
        not isinstance(mounts, list)
        or len(mounts) > protocol.MAX_MOUNTS
        or not all(
            isinstance(value, str)
            and len(value) <= 200
            and posixpath.isabs(value)
            and posixpath.normpath(value) == value
            for value in mounts
        )
    ):
        raise ValueError("invalid mount list")
    return {
        **settings,
        "server": settings["server"].rstrip("/"),
        "services": list(dict.fromkeys(units)),
        "mounts": list(dict.fromkeys(mounts)),
    }


def cpu_times(path: Path = Path("/proc/stat")) -> tuple[int, int]:
    with path.open(encoding="ascii") as source:
        key, *fields = source.readline().split()
    if key != "cpu" or len(fields) < 8:
        raise ValueError("invalid cpu counters")
    values = [int(value) for value in fields[:8]]  # guest counters are already included in user/nice
    return sum(values), values[3] + values[4]


def cpu_percent() -> float | None:
    total, idle = cpu_times()
    time.sleep(0.25)
    end, end_idle = cpu_times()
    if end <= total:
        return None
    return round(100 * min(1, max(0, 1 - (end_idle - idle) / (end - total))), 1)


def memory_percent(path: Path = Path("/proc/meminfo")) -> float | None:
    values = {
        key: int(value)
        for key, value in re.findall(
            r"^(MemTotal|MemAvailable):\s+(\d+) kB$", path.read_text(encoding="ascii"), re.MULTILINE
        )
    }
    total, available = values.get("MemTotal", 0), values.get("MemAvailable")
    if available is None or not 0 <= available <= total or not total:
        return None
    return round(100 * (total - available) / total, 1)


def mount_percent(mount: str) -> float | None:
    if not os.path.ismount(mount):
        return None  # Don't mistake an unmounted data volume for the root file system.
    statvfs = getattr(os, "statvfs", None)
    if statvfs is None:
        return None
    info = statvfs(mount)
    used = info.f_blocks - info.f_bfree
    total = used + info.f_bavail
    return round(100 * used / total, 1) if total > 0 else None


def unit_state(name: str) -> str:
    if not UNIT.fullmatch(name):
        raise ValueError("invalid unit name")
    output = local.run(
        "systemctl", "show", "--property=LoadState,ActiveState", "--", name, timeout=4, ok_codes=(0, 1, 4)
    )
    states = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if states.get("LoadState") == "not-found":
        return "missing"
    return states.get("ActiveState", "unknown")


def read_value(reader, *args):
    result = local.check(lambda: {"value": reader(*args)})
    return result.get("value")


def collect_health(settings: dict) -> dict:
    os_info = platform.freedesktop_os_release()
    docker = local.check(local.containers)
    return {
        "schema_version": 1,
        "kind": "health",
        "distro": os_info.get("ID", "unknown"),
        "release": os_info.get("VERSION_ID", "rolling"),
        "kernel": platform.release(),
        "cpu_percent": read_value(cpu_percent),
        "memory_percent": read_value(memory_percent),
        "mounts": {mount: read_value(mount_percent, mount) for mount in settings["mounts"]},
        "services": {name: read_value(unit_state, name) or "unknown" for name in settings["services"]},
        "docker": docker,
    }


def dnf_command(dnf: str, cache: Path) -> tuple[str, ...]:
    if dnf not in ("dnf", "dnf5"):
        raise ValueError("unsupported package manager")
    return dnf, "-q", "--cacheonly", f"--setopt=logdir={cache}"


def dnf_updates(dnf: str, cache: Path = CACHE) -> dict:
    output = local.run(*dnf_command(dnf, cache), "check-update", ok_codes=(0, 100), timeout=75)
    packages = {}
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 3 and "." in fields[0] and PKG.fullmatch(fields[0]) and fields[1][0].isdigit():
            packages[fields[0]] = {"name": fields[0], "candidate": fields[1]}
    return {"total": len(packages), "packages": list(packages.values())[: local.ROW_LIMIT]}


def dnf_cves(dnf: str, cache: Path = CACHE) -> dict:
    command = (*dnf_command(dnf, cache), "advisory" if dnf == "dnf5" else "updateinfo")
    # An empty available list without any security metadata is not proof the host is patched.
    if not DNF_ADVISORY.search(local.run(*command, "list", "--all", "--security", timeout=90)):
        return {"status": "unavailable"}
    output = local.run(*command, "info", "--updates", "--security", timeout=90)
    rows: dict[str, dict] = {}
    advisories: set[str] = set()
    for block in re.split(r"(?=^\s*(?:Update ID|Advisory ID|Name)\s*:)", output, flags=re.MULTILINE):
        match = DNF_ADVISORY.search(block)
        if not match:
            continue
        advisories.add(match[0])
        # DNF4 and DNF5 both label vendor priority as Severity.
        priority = re.search(r"^\s*Severity\s*:\s*(\w+)", block, re.MULTILINE)
        rating = (
            {"important": "high", "moderate": "medium"}.get(priority[1].lower(), priority[1]) if priority else "unknown"
        )
        level = local.severity(rating)
        for cve in local.CVE_ID.findall(block):
            if cve not in rows or local.SEVERITIES.index(level) < local.SEVERITIES.index(rows[cve]["severity"]):
                rows[cve] = {"id": cve, "severity": level}
    return {**local.findings(rows.values()), "advisory_total": len(advisories), "advisories": sorted(advisories)[:100]}


def arch_updates() -> dict:
    output = local.run("checkupdates", "--nocolor", ok_codes=(0, 2), timeout=90)
    rows = []
    for line in output.splitlines():
        match = re.fullmatch(r"(\S+) (\S+) -> (\S+)", line)
        if match:
            rows.append(dict(zip(("name", "installed", "candidate"), match.groups())))
    return {"total": len(rows), "packages": rows[: local.ROW_LIMIT]}


def newer_or_equal(installed: str, advisory_version: str) -> bool:
    if not all(re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._+:-]{0,127}", v) for v in (installed, advisory_version)):
        raise ValueError("invalid Arch package version")
    return int(local.run("vercmp", installed, advisory_version)) >= 0


def arch_cves(cache: Path) -> dict:
    installed = dict(line.split(maxsplit=1) for line in local.run("pacman", "-Qn").splitlines() if line)
    if not installed:
        return {"status": "unavailable"}
    rows: dict[tuple[str, str], dict] = {}
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        path = Path(temp) / "arch-security.json"
        local.run(
            "curl",
            "-q",
            "--fail",
            "--silent",
            "--proto",
            "=https",
            "--max-filesize",
            "8388608",
            "--output",
            str(path),
            ARCH_FEED,
            timeout=75,
        )
        groups = json.loads(path.read_bytes())
    if not isinstance(groups, list) or not groups:
        raise ValueError("invalid Arch Security Tracker feed")
    for group in groups:
        if group.get("status") not in ("Vulnerable", "Fixed", "Testing") or not group.get("affected"):
            continue
        for package in sorted(set(group["packages"]) & installed.keys()):
            version, fixed = installed[package], group.get("fixed")
            if newer_or_equal(version, group["affected"]) and (not fixed or not newer_or_equal(version, fixed)):
                for cve in group["issues"]:
                    if local.CVE_ID.fullmatch(cve):
                        level = local.severity(group["severity"])
                        key = (cve, package)
                        if key not in rows or local.SEVERITIES.index(level) < local.SEVERITIES.index(
                            rows[key]["severity"]
                        ):
                            rows[key] = {
                                "id": cve,
                                "severity": level,
                                "package": package,
                                "installed": version,
                                "fixed": fixed,
                            }
    return local.findings(rows.values())


def firewall(distro: str) -> dict:
    if distro == "ubuntu" or (distro in ("arch", "omarchy") and shutil.which("ufw")):
        return {"backend": "ufw", **local.ufw()}
    if shutil.which("firewall-cmd"):
        status = local.run("firewall-cmd", "--state", ok_codes=(0, 252)).strip()
        if status == "not running":
            return {"backend": "firewalld", "active": False}
        if status != "running":
            raise ValueError("unknown firewalld state")
        zone = local.run("firewall-cmd", "--get-default-zone").strip()
        active = local.run("firewall-cmd", "--get-active-zones").splitlines()
        zones = [line.split()[0] for line in active if line and not line[0].isspace()][:32]
        return {"backend": "firewalld", "active": True, "default_zone": zone, "active_zones": zones}
    if shutil.which("nft"):
        data = json.loads(local.run("nft", "-j", "list", "ruleset"))
        # Report base-chain policies only; an accept chain alone does not prove the host is exposed.
        policies = sorted(
            {
                item["chain"].get("policy", "unknown")
                for item in data["nftables"]
                if "chain" in item and item["chain"].get("hook") == "input"
            }
        )
        return {"backend": "nftables", "input_policies": policies}
    raise FileNotFoundError("supported firewall CLI")


def collect_posture(settings: dict, cache: Path) -> dict:
    os_info = platform.freedesktop_os_release()
    distro = os_info.get("ID", "unknown")
    unknown: dict = {"status": "unavailable"}
    result = {
        "schema_version": 1,
        "kind": "posture",
        "distro": distro,
        "updates": unknown,
        "cves": unknown,
        "firewall": local.check(firewall, distro),
    }
    if distro == "ubuntu" and local.RELEASES.get(os_info.get("VERSION_ID", "")) == os_info.get("VERSION_CODENAME", "!"):
        result.update(
            updates=local.check(local.updates),
            cves=local.check(local.ubuntu_cves, os_info["VERSION_CODENAME"], cache),
            unattended=local.check(local.unattended),
            source="canonical",
        )
    elif distro in ("rhel", "rocky", "fedora"):
        dnf = "dnf5" if shutil.which("dnf5") else "dnf"
        result.update(
            updates=local.check(dnf_updates, dnf, cache), cves=local.check(dnf_cves, dnf, cache), source="dnf"
        )
    elif distro in ("arch", "omarchy"):
        result.update(updates=local.check(arch_updates), cves=local.check(arch_cves, cache), source="arch")
    if settings.get("scan_images") is True:
        docker = local.check(local.containers)
        if docker["status"] == "ok" and shutil.which("trivy"):
            images = {row["image_id"]: row["image"] for row in docker["containers"]}
            result["image_cves"] = {
                "status": "ok",
                "total": len(images),
                "images": {
                    ref: {**local.check(local.image_cves, ref, cache), "image": images[ref][:200]}
                    for ref in sorted(images)[: local.IMAGE_LIMIT]
                },
            }
        else:
            result["image_cves"] = unknown
    return result


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # never send the agent secret to another origin


def submit(settings: dict, report: dict) -> None:
    payload = json.dumps(report, separators=(",", ":"), allow_nan=False).encode()
    if len(payload) > protocol.MAX_REPORT_BYTES:
        raise ValueError("server report is too large")
    context = ssl.create_default_context(cafile=settings.get("ca_file"))
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())
    request = Request(  # nosec B310 - config requires HTTPS and redirects are disabled
        settings["server"] + protocol.REPORT_PATH,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + settings["token"],
        },
        method="POST",
    )
    with opener.open(request, timeout=15) as response:  # nosec B310 - HTTPS-only origin
        if response.status != 204:
            raise ValueError("unexpected ingest response")


_CONFIG_OR_REPORT_ERROR = (OSError, ValueError, KeyError, TypeError)


def main(kind: str) -> int:
    if kind not in ("health", "posture"):
        return 2
    try:
        settings = config(CONFIG)
        if kind == "health":
            report = collect_health(settings)
        else:
            CACHE.mkdir(mode=0o700, exist_ok=True)
            report = collect_posture(settings, CACHE)
        submit(settings, report)
    except _CONFIG_OR_REPORT_ERROR as exc:
        LOG.error("%s reporting failed (%s, HTTP %s)", kind, type(exc).__name__, getattr(exc, "code", "n/a"))
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(main(sys.argv[1]) if len(sys.argv) == 2 else 2)
