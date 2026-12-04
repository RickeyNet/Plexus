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
import subprocess  # nosec B404 - exception type only; commands run through ubuntu_host_monitor.run
import sys
import tempfile
import time
from collections.abc import Container, Iterator
from datetime import datetime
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
# Debian stable releases whose system Python is 3.10+; the tracker keys its JSON by source package.
DEBIAN_RELEASES = {"12": "bookworm", "13": "trixie"}
DEBIAN_FEED = "https://security-tracker.debian.org/tracker/data/json"
DEBIAN_FEED_BYTES = 160 * 1024 * 1024
# Debian Policy: an optional numeric epoch, then an upstream version starting with a digit.
DEBIAN_VERSION = re.compile(r"(?:[0-9]+:)?[0-9][A-Za-z0-9.+~:-]{0,127}")
DEBIAN_URGENCY = {"unimportant": "negligible", "low": "low", "medium": "medium", "high": "high"}
JSON_SPACE = re.compile(r"[ \t\n\r]*")
MD_HEADER = re.compile(r"(md[\w-]{1,32}) : (active|broken|inactive)((?: \((?:read-only|auto-read-only)\))?)(.*)")
MD_MEMBER = re.compile(r"\S+\[\d+\]((?:\([WJFSR]\))*)")
MD_SYNC = re.compile(r"\b(resync|recovery|reshape|check) =\s*(\d{1,3}\.\d)%")
ZFS_HEALTH = ("ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "REMOVED", "UNAVAIL")
ZFS_POOL = re.compile(r"[A-Za-z][\w.: -]{0,199}")
SMART_DEVICE = re.compile(r"/dev/[A-Za-z0-9_][\w/-]{0,60}")
SMART_TYPE = re.compile(r"[a-z][a-z0-9_,+-]{0,39}")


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


def os_release() -> dict:
    # An unreadable os-release must not cost the heartbeat; the host is then simply unrecognised.
    try:
        return platform.freedesktop_os_release()
    except OSError:
        return {}


def family(os_info: dict) -> str | None:
    """The package and advisory family the agent knows how to assess, if any."""
    distro, like = os_info.get("ID", ""), os_info.get("ID_LIKE", "").split()
    if distro == "ubuntu":
        return "ubuntu"
    if distro in ("rhel", "rocky", "fedora"):
        return "dnf"
    if distro in ("arch", "omarchy"):
        return "arch"
    # Ubuntu derivatives also list debian in ID_LIKE, but their packages are Ubuntu's.
    if distro == "debian" or ("debian" in like and "ubuntu" not in like):
        return "debian"
    return None


def md_arrays(path: Path = Path("/proc/mdstat")) -> dict:
    """Linux software RAID state as the kernel prints it; no md module means unavailable."""
    arrays: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        header = MD_HEADER.fullmatch(line.rstrip())
        if header:
            name, state, read_only, rest = header.groups()
            tokens = rest.split()
            level = tokens.pop(0) if tokens and "[" not in tokens[0] else None
            members = [MD_MEMBER.fullmatch(token) for token in tokens]
            if not all(members) or (level is not None and not re.fullmatch(r"[a-z][a-z0-9]{0,15}", level)):
                raise ValueError("unrecognized md array line")
            flags = [member[1] for member in members if member]
            arrays.append(
                {
                    "name": name,
                    "state": state,
                    "read_only": bool(read_only),
                    "level": level,
                    "devices": None,
                    "working": None,
                    "failed": sum("(F)" in value for value in flags),
                    "spares": sum("(S)" in value for value in flags),
                    "sync": None,
                    "progress": None,
                }
            )
            continue
        if not arrays:
            continue
        array = arrays[-1]
        disks = re.search(r" \[(\d{1,4})/(\d{1,4})\] \[[U_]+\]", line)
        if disks and array["devices"] is None:
            array["devices"], array["working"] = int(disks[1]), int(disks[2])
        sync = MD_SYNC.search(line)
        if sync and array["sync"] is None:
            array["sync"], array["progress"] = sync[1], min(100.0, float(sync[2]))
        pending = re.search(r"\bresync=(DELAYED|PENDING)\b", line)
        if pending and array["sync"] is None:
            array["sync"] = pending[1].lower()
    return {"total": len(arrays), "arrays": arrays[: protocol.MAX_ARRAYS]}


def zfs_pools(control: Path = Path("/dev/zfs")) -> dict:
    if not control.exists():
        raise FileNotFoundError("ZFS kernel module")  # zpool may be installed without the module
    pools = []
    for line in local.run("zpool", "list", "-H", "-o", "name,health", timeout=15).splitlines():
        name, _, health = line.partition("\t")
        if not ZFS_POOL.fullmatch(name) or health not in ZFS_HEALTH:
            raise ValueError("unrecognized zpool output")
        pools.append({"name": name, "health": health})
    return {"total": len(pools), "pools": pools[: protocol.MAX_ARRAYS]}


def smart_result(output: str) -> tuple[object, object]:
    """smart_status.passed and smartctl.exit_status from one smartctl --json run, if present."""
    try:
        report = json.loads(output)
    except ValueError:
        return None, None
    if not isinstance(report, dict):
        return None, None
    smart, tool = report.get("smart_status"), report.get("smartctl")
    return (
        smart.get("passed") if isinstance(smart, dict) else None,
        tool.get("exit_status") if isinstance(tool, dict) else None,
    )


def smart_disks() -> dict:
    """SMART overall health per disk, skipping (never waking) disks in standby or sleep."""
    scan = json.loads(local.run("smartctl", "--scan", "--json", timeout=30))
    devices = scan.get("devices", []) if isinstance(scan, dict) else None  # absent when nothing was found
    if not isinstance(devices, list) or not all(isinstance(device, dict) for device in devices):
        raise ValueError("unrecognized smartctl scan")
    disks = []
    for device in devices[: protocol.MAX_DISKS]:
        name, kind = device.get("name"), device.get("type")
        if not (isinstance(name, str) and SMART_DEVICE.fullmatch(name) and ".." not in name):
            raise ValueError("unrecognized smartctl device")
        if not (isinstance(kind, str) and SMART_TYPE.fullmatch(kind)):
            raise ValueError("unrecognized smartctl device type")
        # The exit status is a bit mask (bit 3 = DISK FAILING); a skipped standby disk exits 0.
        try:
            output = local.run(
                "smartctl",
                "--json",
                "--health",
                "--nocheck=standby,0",
                f"--device={kind}",
                name,
                timeout=30,
                ok_codes=tuple(range(256)),
            )
        except subprocess.SubprocessError:  # one hung or killed read must not hide the other disks
            output = ""
        passed, status = smart_result(output)
        if passed is False or (isinstance(status, int) and status & 8):
            health = "failing"
        elif passed is True:
            health = "passed"
        else:
            health = "unknown"  # standby, no SMART support, or the device could not be read
        disks.append({"name": name, "health": health})
    return {"total": len(devices), "disks": disks}


def collect_health(settings: dict) -> dict:
    os_info = os_release()
    docker = local.check(local.containers)
    return {
        "schema_version": 1,
        "kind": "health",
        "distro": (os_info.get("ID") or "unknown")[:200],
        "release": (os_info.get("VERSION_ID") or "rolling")[:200],
        "kernel": platform.release()[:200] or "unknown",
        "cpu_percent": read_value(cpu_percent),
        "memory_percent": read_value(memory_percent),
        "mounts": {mount: read_value(mount_percent, mount) for mount in settings["mounts"]},
        "services": {name: read_value(unit_state, name) or "unknown" for name in settings["services"]},
        "docker": docker,
        # md and ZFS state come from kernel memory and are cheap every minute; SMART is in posture.
        "storage": {"md": local.check(md_arrays), "zfs": local.check(zfs_pools)},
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
        local.download(ARCH_FEED, path, 8388608, timeout=75)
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


def debian_sources() -> dict[str, set[str]]:
    """Installed source packages and versions; Debian's tracker is keyed by source package."""
    output = local.run(
        "dpkg-query", "--show", "--showformat=${db:Status-Status}\t${source:Package}\t${source:Version}\n", timeout=60
    )
    sources: dict[str, set[str]] = {}
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and fields[0] == "installed" and PKG.fullmatch(fields[1]):
            if not DEBIAN_VERSION.fullmatch(fields[2]):
                raise ValueError("invalid Debian package version")
            sources.setdefault(fields[1], set()).add(fields[2])
    return sources


def debian_older(installed: str, fixed: str) -> bool:
    if not (DEBIAN_VERSION.fullmatch(installed) and DEBIAN_VERSION.fullmatch(fixed)):
        raise ValueError("invalid Debian package version")
    try:
        local.run("dpkg", "--compare-versions", installed, "lt", fixed, timeout=10)
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:  # dpkg: 0 when the relation holds, 1 when it does not
            return False
        raise
    return True


def tracker_packages(path: Path, wanted: Container[str]) -> Iterator[tuple[str, dict]]:
    """Decode the tracker one source package at a time, keeping only installed ones in memory."""
    text = path.read_text(encoding="utf-8")
    decoder = json.JSONDecoder()
    position = JSON_SPACE.match(text, 0).end()  # type: ignore[union-attr]
    if text[position : position + 1] != "{":
        raise ValueError("invalid Debian Security Tracker feed")
    position = JSON_SPACE.match(text, position + 1).end()  # type: ignore[union-attr]
    if text[position : position + 1] == "}":
        return
    while True:
        name, position = decoder.raw_decode(text, position)
        position = JSON_SPACE.match(text, position).end()  # type: ignore[union-attr]
        if not isinstance(name, str) or text[position : position + 1] != ":":
            raise ValueError("invalid Debian Security Tracker feed")
        value, position = decoder.raw_decode(text, JSON_SPACE.match(text, position + 1).end())  # type: ignore[union-attr]
        if not isinstance(value, dict):
            raise ValueError("invalid Debian Security Tracker feed")
        if name in wanted:
            yield name, value
        position = JSON_SPACE.match(text, position).end()  # type: ignore[union-attr]
        separator = text[position : position + 1]
        position = JSON_SPACE.match(text, position + 1).end()  # type: ignore[union-attr]
        if separator == "}":
            return
        if separator != ",":
            raise ValueError("invalid Debian Security Tracker feed")


def debian_cves(codename: str, cache: Path) -> dict:
    if codename not in DEBIAN_RELEASES.values():
        raise ValueError("unsupported Debian release")
    installed = debian_sources()
    if not installed:
        return {"status": "unavailable"}
    cached = cache / "debian-security-tracker.json"
    if not cached.exists() or time.time() - cached.stat().st_mtime >= local.FEED_TTL:
        with tempfile.TemporaryDirectory(dir=cache) as temp:
            download = Path(temp) / "feed.json"
            local.download(DEBIAN_FEED, download, DEBIAN_FEED_BYTES, timeout=600)
            if download.stat().st_size > DEBIAN_FEED_BYTES:
                raise ValueError("oversized Debian Security Tracker feed")
            download.replace(cached)
    rows: dict[tuple[str, str], dict] = {}
    older: dict[tuple[str, str], bool] = {}
    undetermined = packages = 0
    for package, issues in tracker_packages(cached, installed):
        packages += 1
        for cve, issue in issues.items():
            releases = issue.get("releases") if isinstance(issue, dict) else None
            state = releases.get(codename) if isinstance(releases, dict) else None
            if not local.CVE_ID.fullmatch(cve) or not isinstance(state, dict):
                continue
            status = state.get("status")
            if status == "undetermined":
                undetermined += 1
                continue
            fixed = state.get("fixed_version") if status == "resolved" else None
            if status not in ("open", "resolved") or (status == "resolved" and not isinstance(fixed, str)):
                continue
            if isinstance(fixed, str) and not DEBIAN_VERSION.fullmatch(fixed):
                undetermined += 1  # can't compare it, so neither a finding nor proof of a fix
                continue
            for version in sorted(installed[package]):
                # Open issues have no fix in this release yet, so every installed version is affected.
                if isinstance(fixed, str):
                    if (version, fixed) not in older:
                        older[(version, fixed)] = debian_older(version, fixed)
                    if not older[(version, fixed)]:
                        continue
                rows[(cve, package)] = {
                    "id": cve,
                    "severity": local.severity(DEBIAN_URGENCY.get(str(state.get("urgency")), "unknown")),
                    "package": package,
                    "installed": version,
                    "fixed": fixed,
                }
                break
    if not packages:
        raise ValueError("Debian Security Tracker has none of the installed source packages")
    return {
        **local.findings(rows.values()),
        "incomplete": undetermined,
        "feed_fetched_at": datetime.fromtimestamp(cached.stat().st_mtime, local.UTC).isoformat(),
    }


def firewall(kind: str | None) -> dict:
    """Firewall state by distribution family (see ``family``)."""
    if kind == "ubuntu" or (kind in ("arch", "debian") and shutil.which("ufw")):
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
    os_info = os_release()
    distro, kind = (os_info.get("ID") or "unknown")[:200], family(os_info)
    release, codename = os_info.get("VERSION_ID", ""), os_info.get("VERSION_CODENAME", "")
    unknown: dict = {"status": "unavailable"}
    # Not assessed is a plain statement about the distribution, not a failed or clean read.
    unsupported: dict = {"status": "unsupported"}
    result = {
        "schema_version": 1,
        "kind": "posture",
        "distro": distro,
        "updates": unsupported,
        "cves": unsupported,
        "firewall": local.check(firewall, kind),
        "smart": local.check(smart_disks),
    }
    if kind == "ubuntu" and codename and local.RELEASES.get(release) == codename:
        result.update(
            updates=local.check(local.updates),
            cves=local.check(local.ubuntu_cves, codename, cache),
            unattended=local.check(local.unattended),
            source="canonical",
        )
    elif kind == "dnf":
        dnf = "dnf5" if shutil.which("dnf5") else "dnf"
        result.update(
            updates=local.check(dnf_updates, dnf, cache), cves=local.check(dnf_cves, dnf, cache), source="dnf"
        )
    elif kind == "arch":
        result.update(updates=local.check(arch_updates), cves=local.check(arch_cves, cache), source="arch")
    elif kind == "debian":
        # APT state is the same on derivatives; Debian's CVE data only describes Debian's own archive.
        debian = distro == "debian" and codename and DEBIAN_RELEASES.get(release) == codename
        result.update(
            updates=local.check(local.updates),
            unattended=local.check(local.unattended),
            cves=local.check(debian_cves, codename, cache) if debian else unsupported,
            source="debian",
        )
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
