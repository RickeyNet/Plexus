"""Fleet agent parsers use sample outputs; enrollment and alerts use test PostgreSQL."""

import io
import json
import os
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import routes.database as db
from netcontrol import server_agent_protocol as protocol, server_health_agent as agent
from netcontrol.mcp.auth import generate_token, hash_token
from netcontrol.routes import server_agents as endpoints
from pydantic import ValidationError
from routes.db import server_agents as store
from starlette.testclient import TestClient

from mcp_helpers import admin_client


@pytest.mark.parametrize(
    ("manager", "heading"),
    [
        ("dnf", "Update ID: RLSA-2025:1111"),
        ("dnf5", "Name : FEDORA-2025-abcd"),
    ],
)
def test_dnf_security_metadata_is_required_and_parsed(monkeypatch, manager, heading):
    responses = iter(["", heading, f"{heading}\n Severity: Important\n CVEs: CVE-2025-12345\n : CVE-2025-12345"])
    monkeypatch.setattr(agent.local, "run", lambda *args, **kwargs: next(responses))
    assert agent.dnf_cves(manager) == {"status": "unavailable"}
    result = agent.dnf_cves(manager)
    assert result["advisory_total"] == 1
    assert result["findings"] == [{"id": "CVE-2025-12345", "severity": "high"}]


def test_pending_updates_exit_codes_and_parsers(monkeypatch):
    def run(*args, **kwargs):
        if args[0] == "dnf5":
            assert kwargs["ok_codes"] == (0, 100)
            return "openssl.x86_64  3.1-2.fc44   updates\n"
        assert kwargs["ok_codes"] == (0, 2)
        return "openssl 3.1-1 -> 3.1-2\n"

    monkeypatch.setattr(agent.local, "run", run)
    assert agent.dnf_updates("dnf5")["packages"] == [{"name": "openssl.x86_64", "candidate": "3.1-2.fc44"}]
    assert agent.arch_updates()["packages"] == [{"name": "openssl", "installed": "3.1-1", "candidate": "3.1-2"}]


@pytest.mark.parametrize(
    ("distro", "source", "inventory"),
    [
        ("ubuntu", "canonical", "dpkg_packages"),
        ("arch", "arch", "pacman_packages"),
        ("omarchy", "arch", "pacman_packages"),
        ("rhel", "dnf", None),
        ("rocky", "dnf", None),
        ("fedora", "dnf", None),
    ],
)
def test_posture_dispatches_by_release(monkeypatch, tmp_path, distro, source, inventory):
    monkeypatch.setattr(
        agent.platform,
        "freedesktop_os_release",
        lambda: {
            "ID": distro,
            "VERSION_ID": "24.04",
            "VERSION_CODENAME": "noble",
        },
    )
    monkeypatch.setattr(agent.local, "check", lambda reader, *args: {"status": "ok", "reader": reader.__name__})
    report = agent.collect_posture({}, tmp_path)
    assert report["source"] == source
    assert (report["release"], report["codename"]) == ("24.04", "noble")
    if inventory:
        # Plexus assesses the inventory; the agent downloads no feed.
        assert report["packages"]["reader"] == inventory
        assert "cves" not in report
    else:
        assert report["cves"]["reader"] == "dnf_cves"
        assert "packages" not in report


@pytest.mark.parametrize(
    ("os_info", "family"),
    [
        ({"ID": "debian"}, "debian"),
        ({"ID": "raspbian", "ID_LIKE": "debian"}, "debian"),
        ({"ID": "linuxmint", "ID_LIKE": "ubuntu debian"}, None),
        ({"ID": "ubuntu", "ID_LIKE": "debian"}, "ubuntu"),
        ({"ID": "rocky", "ID_LIKE": "rhel centos fedora"}, "dnf"),
        ({"ID": "gentoo"}, None),
        ({}, None),
    ],
)
def test_family_uses_id_and_id_like(os_info, family):
    assert agent.family(os_info) == family


@pytest.mark.parametrize(
    "os_info",
    [
        {"ID": "debian", "VERSION_ID": "12", "VERSION_CODENAME": "bookworm"},
        {"ID": "debian", "VERSION_ID": "13", "VERSION_CODENAME": "trixie"},
        {"ID": "debian", "VERSION_CODENAME": "forky"},
        {"ID": "raspbian", "ID_LIKE": "debian", "VERSION_ID": "12", "VERSION_CODENAME": "bookworm"},
    ],
)
def test_debian_family_posture(monkeypatch, tmp_path, os_info):
    monkeypatch.setattr(agent.platform, "freedesktop_os_release", lambda: os_info)
    monkeypatch.setattr(agent.local, "check", lambda reader, *args: {"status": "ok", "reader": reader.__name__})
    report = agent.collect_posture({}, tmp_path)
    assert report["source"] == "debian"
    assert report["updates"]["reader"] == "updates"
    assert report["unattended"]["reader"] == "unattended"
    assert report["smart"]["reader"] == "smart_disks"
    # Whether a feed covers the release (and a derivative's archive) is decided by Plexus.
    assert report["packages"]["reader"] == "dpkg_packages"
    assert report["distro"] == os_info["ID"]


def test_unrecognised_distribution_reports_health_and_says_not_assessed(monkeypatch, tmp_path):
    def missing():
        raise OSError("no os-release")

    monkeypatch.setattr(agent.platform, "freedesktop_os_release", missing)
    monkeypatch.setattr(agent.local, "check", lambda reader, *args: {"status": "unavailable"})
    health = agent.collect_health({"mounts": [], "services": []})
    assert (health["distro"], health["release"]) == ("unknown", "rolling")
    assert endpoints.HealthReport.model_validate_json(json.dumps(health)).storage is not None
    monkeypatch.setattr(agent.platform, "freedesktop_os_release", lambda: {"ID": "gentoo", "VERSION_ID": ""})
    posture = agent.collect_posture({}, tmp_path)
    assert posture["updates"] == posture["cves"] == {"status": "unsupported"}
    assert "source" not in posture
    assert endpoints.PostureReport.model_validate_json(json.dumps(posture)).cves.status == "unsupported"


MDSTAT = """Personalities : [raid1] [raid6] [raid5] [raid4]
md1 : active raid1 sdb1[1](F) sda1[0]
      976630464 blocks super 1.2 [2/1] [U_]
      [==>..................]  recovery = 12.6% (123456/976630464) finish=80.0min speed=100000K/sec
      bitmap: 1/8 pages [4KB], 65536KB chunk

md0 : active (auto-read-only) raid5 sde[3](S) sdd[2] sdc[1] sdf[0]
      1953260544 blocks super 1.2 level 5, 512k chunk, algorithm 2 [3/3] [UUU]
      \tresync=DELAYED

md127 : inactive sdg[0](S)
      976630488 blocks super 1.2

unused devices: <none>
"""


def test_md_arrays_parse_kernel_mdstat(tmp_path):
    path = tmp_path / "mdstat"
    path.write_text(MDSTAT, encoding="utf-8")
    result = agent.md_arrays(path)
    assert result["total"] == 3
    degraded, delayed, inactive = result["arrays"]
    assert degraded == {
        "name": "md1",
        "state": "active",
        "read_only": False,
        "level": "raid1",
        "devices": 2,
        "working": 1,
        "failed": 1,
        "spares": 0,
        "sync": "recovery",
        "progress": 12.6,
    }
    assert (delayed["read_only"], delayed["level"], delayed["spares"], delayed["sync"]) == (True, "raid5", 1, "delayed")
    assert (delayed["devices"], delayed["working"]) == (3, 3)
    assert (inactive["state"], inactive["level"], inactive["devices"]) == ("inactive", None, None)
    path.write_text("Personalities : \nunused devices: <none>\n", encoding="utf-8")
    assert agent.md_arrays(path) == {"total": 0, "arrays": []}
    path.write_text("md0 : active raid1 --option\n", encoding="utf-8")
    with pytest.raises(ValueError):
        agent.md_arrays(path)
    assert agent.local.check(agent.md_arrays, tmp_path / "absent") == {"status": "unavailable"}


def test_zfs_pools_need_the_module_and_known_health(monkeypatch, tmp_path):
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return "tank\tONLINE\nmedia pool\tDEGRADED\n"

    monkeypatch.setattr(agent.local, "run", run)
    assert agent.local.check(agent.zfs_pools, tmp_path / "zfs") == {"status": "unavailable"}
    assert calls == []
    control = tmp_path / "zfs"
    control.write_text("", encoding="ascii")
    assert agent.zfs_pools(control)["pools"] == [
        {"name": "tank", "health": "ONLINE"},
        {"name": "media pool", "health": "DEGRADED"},
    ]
    assert calls == [("zpool", "list", "-H", "-o", "name,health")]
    monkeypatch.setattr(agent.local, "run", lambda *args, **kwargs: "tank\tSUSPENDED\n")
    assert agent.local.check(agent.zfs_pools, control) == {"status": "error"}


def test_smart_health_never_wakes_disks_and_failing_wins(monkeypatch):
    scan = {
        "devices": [
            {"name": "/dev/sda", "type": "sat"},
            {"name": "/dev/sdb", "type": "sat"},
            {"name": "/dev/sdc", "type": "scsi"},
            {"name": "/dev/nvme0", "type": "nvme"},
            {"name": "/dev/sdd", "type": "sat"},
            {"name": "/dev/sde", "type": "sat"},
        ]
    }
    replies = {
        "/dev/sda": {"smartctl": {"exit_status": 64}, "smart_status": {"passed": True}},
        "/dev/sdb": {"smartctl": {"exit_status": 24}, "smart_status": {"passed": False}},
        "/dev/sdc": {"smartctl": {"exit_status": 0}},  # skipped while in standby
        "/dev/nvme0": {"smartctl": {"exit_status": 8}},
    }
    commands = []

    def run(*args, **kwargs):
        commands.append(args)
        if "--scan" in args:
            return json.dumps(scan)
        assert "--nocheck=standby,0" in args and 0 in kwargs["ok_codes"] and 8 in kwargs["ok_codes"]
        if args[-1] == "/dev/sdd":
            raise agent.subprocess.TimeoutExpired(args, 30)
        return json.dumps(replies[args[-1]]) if args[-1] in replies else "not json"

    monkeypatch.setattr(agent.local, "run", run)
    result = agent.smart_disks()
    assert result["total"] == 6
    assert [disk["health"] for disk in result["disks"]] == [
        "passed",
        "failing",
        "unknown",
        "failing",
        "unknown",
        "unknown",
    ]
    assert commands[1] == ("smartctl", "--json", "--health", "--nocheck=standby,0", "--device=sat", "/dev/sda")
    monkeypatch.setattr(agent.local, "run", lambda *args, **kwargs: json.dumps({"json_format_version": [1, 0]}))
    assert agent.smart_disks() == {"total": 0, "disks": []}
    monkeypatch.setattr(
        agent.local, "run", lambda *args, **kwargs: json.dumps({"devices": [{"name": "-x", "type": "sat"}]})
    )
    with pytest.raises(ValueError):
        agent.smart_disks()


def test_firewall_uses_ufw_on_debian_only_when_installed(monkeypatch):
    monkeypatch.setattr(agent.local, "ufw", lambda: {"active": True, "incoming": "deny"})
    monkeypatch.setattr(agent.shutil, "which", lambda cmd: cmd if cmd in ("ufw", "nft") else None)
    assert agent.firewall("debian")["backend"] == "ufw"
    monkeypatch.setattr(agent.shutil, "which", lambda cmd: cmd if cmd == "nft" else None)
    monkeypatch.setattr(
        agent.local,
        "run",
        lambda *args, **kwargs: json.dumps({"nftables": [{"chain": {"hook": "input", "policy": "drop"}}]}),
    )
    assert agent.firewall("debian") == {"backend": "nftables", "input_policies": ["drop"]}


def test_config_requires_tls_and_rejects_option_like_units(monkeypatch, tmp_path):
    path = tmp_path / "agent.json"
    token = generate_token(protocol.TOKEN_PREFIX)[0]
    good = {"server": "https://localhost/", "token": token, "services": ["sshd.service", "sshd.service"]}
    if os.name == "nt":
        # Windows tests can validate the JSON but don't apply POSIX permissions.
        original = Path.stat
        from types import SimpleNamespace

        monkeypatch.setattr(
            Path, "stat", lambda self, **kw: SimpleNamespace(st_mode=0o600) if self == path else original(self, **kw)
        )
    for patch in ({"server": "http://localhost"}, {"server": "https://user@localhost"}, {"services": ["--all"]}):
        path.write_text(json.dumps({**good, **patch}), encoding="utf-8")
        path.chmod(0o600)
        with pytest.raises(ValueError):
            agent.config(path)
    path.write_text(json.dumps(good), encoding="utf-8")
    settings = agent.config(path)
    assert settings["server"] == "https://localhost"
    assert settings["services"] == ["sshd.service"]
    assert settings["mounts"] == ["/"]


def test_firewall_and_os_counters(monkeypatch, tmp_path):
    fixtures = {
        "--state": "running",
        "--get-default-zone": "public",
        "--get-active-zones": "public\n  interfaces: eth0\nwork\n  interfaces: eth1\n",
        "sshd.service": "LoadState=loaded\nActiveState=failed\n",
    }
    monkeypatch.setattr(agent.shutil, "which", lambda cmd: cmd if cmd == "firewall-cmd" else None)
    monkeypatch.setattr(agent.local, "run", lambda *args, **kw: fixtures[args[-1]])
    assert agent.firewall("dnf")["active_zones"] == ["public", "work"]
    assert agent.unit_state("sshd.service") == "failed"
    path = tmp_path / "meminfo"
    path.write_text("MemAvailable: 400 kB\nMemTotal: 1000 kB\n", encoding="ascii")
    assert agent.memory_percent(path) == 60
    path.write_text("cpu 1 2 3 4 5 6 7 8 9 10\n", encoding="ascii")
    assert agent.cpu_times(path) == (36, 9)


def health(**overrides):
    return {
        "kind": "health",
        "distro": "rocky",
        "schema_version": 1,
        "release": "9.9",
        "kernel": "6.0",
        "cpu_percent": 53.5,
        "memory_percent": 37,
        "mounts": {"/": 95, "/data": None},
        "services": {"sshd.service": "failed"},
        "docker": {
            "status": "ok",
            "total": 1,
            "containers": [
                {
                    "id": "box",
                    "name": "box",
                    "image": "app",
                    "image_id": "ref",
                    "state": "running",
                    "health": "unhealthy",
                    "restarts": 2,
                },
            ],
        },
        **overrides,
    }


WINDOWS_AGENT = Path(__file__).parents[1] / "deploy" / "windows" / "server-agent"
# The report the Windows agent's own tests (tests/windows_agent, Pester) prove it builds.
WINDOWS_HEALTH = Path(__file__).parent / "windows_agent" / "health-report.json"


def test_windows_installer_ships_only_the_complete_script_set(monkeypatch, request, tmp_path):
    client = admin_client(monkeypatch, request)
    url = "/api/admin/server-agents/windows/installer.zip"
    scripts = {
        "Install-PlexusServerAgent.ps1",
        "Uninstall-PlexusServerAgent.ps1",
        "Send-PlexusReport.ps1",
        "PlexusServerAgent.psd1",
        "PlexusServerAgent.psm1",
    }
    # Simulate an installation with a local script, then an incomplete upgrade.
    directory = tmp_path / "deploy" / "windows" / "server-agent"
    directory.mkdir(parents=True)
    monkeypatch.setattr(endpoints, "__file__", str(tmp_path / "netcontrol" / "routes" / "server_agents.py"))
    for name in scripts:
        (directory / name).write_bytes((WINDOWS_AGENT / name).read_bytes())
    (directory / "LocalSettings.ps1").write_text("# local only", encoding="utf-8")

    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert sorted(archive.namelist()) == sorted(scripts)
        for name in scripts:
            assert archive.read(name) == (WINDOWS_AGENT / name).read_bytes()

    (directory / "PlexusServerAgent.psm1").unlink()
    assert client.get(url).status_code == 503


def test_windows_agent_repeats_the_protocol_constants():
    manifest = (WINDOWS_AGENT / "PlexusServerAgent.psd1").read_text(encoding="utf-8")
    block = manifest.split("Protocol = @{", 1)[1]
    values = dict(re.findall(r"^\s*(\w+)\s*=\s*'?([^'\n]+?)'?\s*$", block[: block.index("}")], re.MULTILINE))
    assert values == {
        "ReportPath": protocol.REPORT_PATH,
        "TokenPrefix": protocol.TOKEN_PREFIX,
        "HealthInterval": str(protocol.HEALTH_INTERVAL),
        "MaxReportBytes": str(protocol.MAX_REPORT_BYTES),
        "MaxUnits": str(protocol.MAX_UNITS),
        "MaxMounts": str(protocol.MAX_MOUNTS),
        "MaxDisks": str(protocol.MAX_DISKS),
        "MaxArrays": str(protocol.MAX_ARRAYS),
        "MaxEvents": str(protocol.MAX_EVENTS),
        "PostureInterval": str(protocol.POSTURE_INTERVAL),
        "VirtualizationInterval": str(protocol.VIRTUALIZATION_INTERVAL),
        "MaxVirtualMachines": str(protocol.MAX_VIRTUAL_MACHINES),
        "MaxVmAdapters": str(protocol.MAX_VM_ADAPTERS),
        "MaxVmAddresses": str(protocol.MAX_VM_ADDRESSES),
        "MaxVirtualSwitches": str(protocol.MAX_VIRTUAL_SWITCHES),
        "MaxClusterNodes": str(protocol.MAX_CLUSTER_NODES),
        "MaxHyperVVolumes": str(protocol.MAX_HYPERV_VOLUMES),
    }
    # Two reports fit in the time after which the server calls a posture report stale.
    assert 2 * protocol.POSTURE_INTERVAL < protocol.POSTURE_STALE_SECONDS
    # A server that reports on time is never taken for one that went silent, and no report comes too soon.
    assert protocol.VIRTUALIZATION_MIN_SECONDS < protocol.VIRTUALIZATION_INTERVAL
    assert 2 * protocol.VIRTUALIZATION_INTERVAL < protocol.VIRTUALIZATION_STALE_SECONDS


def test_windows_health_report_is_valid_and_unknown_readings_stay_unknown():
    report = endpoints._BODY.validate_json(WINDOWS_HEALTH.read_bytes())
    assert isinstance(report, endpoints.HealthReport)
    assert (report.distro, report.release, report.uptime_seconds) == ("windows", "2022", 216000)
    assert report.mounts["E:"] is None and report.services["Hidden"] == "unknown"
    # A volume that could not be read is no sample, never a 0% one.
    assert [row for row in endpoints.metric_rows(report) if "E:" in row[1]] == []
    sent = json.loads(WINDOWS_HEALTH.read_text(encoding="utf-8"))
    now = datetime.now(UTC)
    row = {"enrolled_at": now - timedelta(minutes=10), "last_seen_at": now, "health": sent}
    assert endpoints.conditions(row, now)["server_service"][1] == 3  # inactive, paused and missing; unknown is not
    assert "server_disk_percent" not in endpoints.conditions(row, now)  # E: is unknown, so nothing clears
    failed = {
        **sent,
        "cpu_percent": None,
        "memory_percent": None,
        "uptime_seconds": None,
        "mounts": {"C:": None},
        "services": {"W32Time": "unknown"},
    }
    assert endpoints._BODY.validate_python(failed).uptime_seconds is None
    assert endpoints.conditions({**row, "health": failed}, now) == {"server_agent_offline": (None, None)}
    for wrong in (-1, 1.5, "216000", 2**41):
        with pytest.raises(ValidationError):
            endpoints._BODY.validate_python({**sent, "uptime_seconds": wrong})


@pytest.mark.asyncio
async def test_windows_health_report_is_accepted_and_stored():
    import netcontrol.app as app_module

    host = await db.add_host(await db.create_group("Windows"), "files01", "192.0.2.31")
    token, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    assert await store.enroll(host, digest)
    client = TestClient(app_module.app, base_url="https://testserver")
    answer = client.post(
        protocol.REPORT_PATH,
        content=WINDOWS_HEALTH.read_bytes(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    assert (answer.status_code, answer.content) == (204, b"")
    health_row = (await store.detail(host))["health"]
    assert health_row["uptime_seconds"] == 216000
    assert health_row["mounts"] == {"C:": 54.5, "D:\\Data": 87.5, "E:": None}
    assert health_row["services"]["Ghost"] == "missing"
    assert health_row["storage"] == windows_health()["storage"]
    assert [v["value"] for v in await db.query_metric_samples("server_cpu_percent", [host])] == [42.5]


def windows_health(**overrides):
    return {**json.loads(WINDOWS_HEALTH.read_text(encoding="utf-8")), **overrides}


WINDOWS_OK = {"mounts": {"C:": 54.5, "D:\\Data": 87.5}, "services": {"W32Time": "active", "Dnscache": "active"}}


async def enrolled(name, address):
    """An inventory host with an agent, and the agent's token."""
    host = await db.add_host(await db.create_group(name), name, address)
    token, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    assert await store.enroll(host, digest)
    return host, token


def agent_client():
    import netcontrol.app as app_module

    return TestClient(app_module.app, base_url="https://testserver")


def send(client, token, report):
    body = report if isinstance(report, bytes) else json.dumps(report).encode()
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    return client.post(protocol.REPORT_PATH, content=body, headers=headers).status_code


async def silent_for(host, seconds):
    """Move the agent's last check-in back: past 20 seconds the next report is
    accepted, past five minutes the agent counts as not checking in."""
    async with store.connection() as conn:
        await conn.execute(
            """UPDATE server_agents SET last_seen_at = NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION))
               WHERE host_id = ?""",
            (seconds, host),
        )
        await conn.commit()


async def open_metrics(host):
    await endpoints.evaluate_agents()
    keys = await db.list_open_monitoring_alert_keys(host, alert_type="server_agent")
    return sorted(key.rsplit(":", 1)[1] for key in keys)


async def volume_history(host, volume):
    rows = await db.query_metric_samples("server_disk_percent", [host])
    return sorted(row["value"] for row in rows if json.loads(row["labels_json"]) == {"mount": volume})


@pytest.mark.parametrize(
    ("kind", "label"), [("physical_disks", "physical disk"), ("pools", "storage pool"), ("virtual_disks", "virtual disk")]
)
@pytest.mark.parametrize("state", ["healthy", "degraded", "failed", "unknown"])
def test_windows_storage_condition_per_kind(kind, label, state):
    report = windows_health(**WINDOWS_OK)
    checks = report["storage"]["windows"]
    checks["physical_disks"]["items"][0]["health"] = "healthy"
    checks[kind]["items"][0]["health"] = state
    health = endpoints._BODY.validate_python(report).model_dump(exclude_none=True)
    now = datetime.now(UTC)
    found = endpoints.conditions({"last_seen_at": now, "health": health}, now)
    if state == "unknown":
        assert "server_storage" not in found
    elif state == "healthy":
        assert found["server_storage"] == (None, None)
    else:
        assert found["server_storage"] == (f"1 {label}(s) {state}", 1)


@pytest.mark.parametrize("kind", ["physical_disks", "pools", "virtual_disks"])
def test_windows_storage_bounds(kind):
    report = windows_health()
    check = report["storage"]["windows"][kind]
    limit = protocol.MAX_DISKS if kind == "physical_disks" else protocol.MAX_ARRAYS
    check["items"] *= limit + 1
    check["total"] = limit + 1
    with pytest.raises(ValidationError):
        endpoints._BODY.validate_python(report)
    check.update(total=1, items=[{"name": "Example", "health": "ok"}])
    with pytest.raises(ValidationError):
        endpoints._BODY.validate_python(report)


@pytest.mark.asyncio
async def test_windows_storage_alert_survives_incomplete_reports_then_recovers():
    host, token = await enrolled("win-storage", "192.0.2.38")
    client = agent_client()
    report = windows_health(**WINDOWS_OK)
    checks = report["storage"]["windows"]
    checks["pools"]["items"][0]["health"] = "degraded"
    checks["virtual_disks"]["items"][0]["health"] = "failed"
    # A disk with no reading doesn't hide either problem. One host alert, even on a second pass.
    assert send(client, token, report) == 204
    assert await open_metrics(host) == ["server_storage"]
    row = await store.detail(host)
    assert endpoints.conditions(row, datetime.now(UTC))["server_storage"][1] == 2
    assert await open_metrics(host) == ["server_storage"]

    incomplete = windows_health(**WINDOWS_OK)
    incomplete["storage"].pop("windows")  # previous Windows agent
    denied = windows_health(**WINDOWS_OK)
    denied["storage"]["windows"]["physical_disks"] = {"status": "error"}
    healthy = windows_health(**WINDOWS_OK)
    healthy["storage"]["windows"]["physical_disks"]["items"][0]["health"] = "healthy"
    cut = windows_health(**WINDOWS_OK)
    cut["storage"]["windows"]["physical_disks"].update(total=2, items=[{"name": "Disk 0", "health": "healthy"}])
    for partial in (windows_health(**WINDOWS_OK), denied, incomplete, cut):
        await silent_for(host, 30)
        assert send(client, token, partial) == 204
        assert await open_metrics(host) == ["server_storage"]

    await silent_for(host, 30)
    assert send(client, token, healthy) == 204
    assert await open_metrics(host) == []  # Windows sends no SMART posture report


@pytest.mark.parametrize("kind", ["physical_disks", "pools", "virtual_disks"])
@pytest.mark.asyncio
async def test_windows_storage_alert_needs_healthy_count_beyond_detail_limit(kind):
    host, token = await enrolled("win-storage-large", "192.0.2.39")
    client = agent_client()
    report = windows_health(**WINDOWS_OK)
    checks = report["storage"]["windows"]
    checks["physical_disks"]["items"][0]["health"] = "healthy"
    check = checks[kind]
    limit = protocol.MAX_DISKS if kind == "physical_disks" else protocol.MAX_ARRAYS
    total = limit + 1
    check.update(total=total, items=[{"name": f"Device {i}", "health": "healthy"} for i in range(limit)])
    check["items"][0]["health"] = "failed"
    check["healthy_count"] = total - 1
    assert send(client, token, report) == 204
    assert await open_metrics(host) == ["server_storage"]

    async def still_open():
        await silent_for(host, 30)
        assert send(client, token, report) == 204
        assert await open_metrics(host) == ["server_storage"]

    # The same count with healthy details means the omitted device is unknown or faulty.
    check["items"][0]["health"] = "healthy"
    await still_open()
    del check["healthy_count"]  # Older agent: no proof about the omitted device.
    await still_open()

    # The count cannot override a visible unknown or a list cut below the limit.
    check["healthy_count"] = total
    check["items"][0]["health"] = "unknown"
    await still_open()
    check["items"][0]["health"] = "healthy"
    last = check["items"].pop()
    await still_open()

    check["items"].append(last)
    await silent_for(host, 30)
    assert send(client, token, report) == 204
    assert await open_metrics(host) == []


@pytest.mark.asyncio
async def test_windows_alerts_raise_and_resolve_and_history_is_kept():
    host, token = await enrolled("win-alerts", "192.0.2.32")
    client = agent_client()
    # Enrolled five minutes ago and the agent never checked in.
    async with store.connection() as conn:
        await conn.execute(
            "UPDATE server_agents SET enrolled_at = NOW() - INTERVAL '6 minutes' WHERE host_id = ?", (host,)
        )
        await conn.commit()
    assert await open_metrics(host) == ["server_agent_offline"]
    # The first report clears it and raises a full volume and a stopped service.
    full = windows_health(mounts={"C:": 96.5, "D:\\Data": 40.0}, services={"W32Time": "inactive", "Dnscache": "active"})
    assert send(client, token, full) == 204
    assert await open_metrics(host) == ["server_disk_percent", "server_service"]
    assert await open_metrics(host) == ["server_disk_percent", "server_service"]  # one alert each, not one a pass
    # A healthy report sent too soon is refused and clears nothing.
    assert send(client, token, windows_health(**WINDOWS_OK)) == 429
    assert await open_metrics(host) == ["server_disk_percent", "server_service"]
    # Unknown readings (a locked volume, a service that is stopping or cannot be read) clear nothing either.
    await silent_for(host, 30)
    unknown = windows_health(
        mounts={"C:": None, "D:\\Data": 40.0}, services={"W32Time": "unknown", "Dnscache": "stop-pending"}
    )
    assert send(client, token, unknown) == 204
    assert await open_metrics(host) == ["server_disk_percent", "server_service"]
    # Space freed and the service started: both resolve.
    await silent_for(host, 30)
    assert send(client, token, windows_health(**WINDOWS_OK)) == 204
    assert await open_metrics(host) == []
    # A paused service is a stopped one.
    await silent_for(host, 30)
    paused = windows_health(**{**WINDOWS_OK, "services": {"W32Time": "paused", "Dnscache": "active"}})
    assert send(client, token, paused) == 204
    assert await open_metrics(host) == ["server_service"]
    # No check-in for five minutes: raised next to what was open, and resolved by the next report.
    await silent_for(host, 6 * 60)
    assert await open_metrics(host) == ["server_agent_offline", "server_service"]
    assert send(client, token, windows_health(**WINDOWS_OK)) == 204
    assert await open_metrics(host) == []
    # Every accepted report left its readings; the volume that could not be read left none.
    assert await volume_history(host, "C:") == [54.5, 54.5, 54.5, 96.5]
    assert await volume_history(host, "D:\\Data") == [40.0, 40.0, 87.5, 87.5, 87.5]
    assert [row["value"] for row in await db.query_metric_samples("server_memory_percent", [host])] == [61.3] * 5


@pytest.mark.asyncio
async def test_a_malformed_or_oversized_windows_report_is_refused_and_is_no_check_in():
    host, token = await enrolled("win-refused", "192.0.2.33")
    client = agent_client()
    assert send(client, token, windows_health(**WINDOWS_OK)) == 204
    await silent_for(host, 6 * 60)
    before = await store.detail(host)
    malformed = [
        b"{",
        b'{"schema_version": 1, "kind": "health", "distro": "windows"',
        b"[]",
        *(
            windows_health(**change)
            for change in (
                {"hostname": "other"},
                {"host_id": host},
                {"kind": "inventory"},
                {"schema_version": 2},
                {"schema_version": "1"},
                {"cpu_percent": 150},
                {"memory_percent": "61.3"},
                {"uptime_seconds": 216000.5},
                {"mounts": []},
                {"mounts": {"C:": "full"}},
                {"mounts": {"C:": -1}},
                {"mounts": {"V" * 201: 10.0}},
                {"mounts": {f"V{n}:": 10.0 for n in range(protocol.MAX_MOUNTS + 1)}},
                {"services": "W32Time"},
                {"services": {"W32Time": 4}},
                {"services": {"W32Time": ""}},
                {"services": {f"svc{n}": "active" for n in range(protocol.MAX_UNITS + 1)}},
                {"docker": {"status": "fine"}},
            )
        ),
        {key: value for key, value in windows_health().items() if key != "services"},
    ]
    for report in malformed:
        assert send(client, token, report) == 422, report
    assert send(client, token, windows_health(release="9" * protocol.MAX_REPORT_BYTES)) == 413
    # None of them replaced the stored report, left a reading or counted as a check-in.
    assert await store.detail(host) == before
    assert len(await db.query_metric_samples("server_cpu_percent", [host])) == 1
    assert await open_metrics(host) == ["server_agent_offline"]
    # The agent's next good report is taken as usual.
    assert send(client, token, windows_health(**WINDOWS_OK)) == 204
    assert await open_metrics(host) == []


@pytest.mark.asyncio
async def test_a_revoked_or_replaced_windows_token_is_refused(monkeypatch):
    import netcontrol.app as app_module

    host, token = await enrolled("win-revoked", "192.0.2.34")
    client = agent_client()
    assert send(client, token, windows_health()) == 204  # a stopped, a paused and a missing service
    assert await open_metrics(host) == ["server_service"]
    # A new token replaces the old one at once; what the server knows of the host stays.
    replaced, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    assert await store.rotate(host, digest)
    await silent_for(host, 30)
    assert send(client, token, windows_health(**WINDOWS_OK)) == 401
    assert await open_metrics(host) == ["server_service"]
    assert send(client, replaced, windows_health()) == 204
    # Revoked: its alerts close, and no report, good or bad, is taken or answered with anything but 401.
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "general-test-credential")
    admin = {"X-API-Token": "general-test-credential"}
    assert client.delete(f"/api/admin/server-agents/{host}", headers=admin).status_code == 204
    assert await open_metrics(host) == []
    for old in (token, replaced):
        assert send(client, old, windows_health()) == 401
        assert send(client, old, b"{") == 401
        assert send(client, old, b" " * (protocol.MAX_REPORT_BYTES + 1)) == 401
    assert await store.detail(host) is None
    assert await open_metrics(host) == []
    # The readings it sent while enrolled are kept.
    assert [row["value"] for row in await db.query_metric_samples("server_cpu_percent", [host])] == [42.5, 42.5]
    # Enrolled again, the host starts with no report, and only the new token works.
    fresh, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    assert await store.enroll(host, digest)
    assert (await store.detail(host))["health"] is None
    assert await open_metrics(host) == []
    assert send(client, replaced, windows_health()) == 401
    assert send(client, fresh, windows_health(**WINDOWS_OK)) == 204
    assert await open_metrics(host) == []


@pytest.mark.asyncio
async def test_an_old_linux_agent_reports_and_alerts_as_before():
    """An agent of the first release: no storage, uptime, release, kernel or
    package inventory in its reports, and its own CVE check."""
    host, token = await enrolled("old-linux", "192.0.2.35")
    client = agent_client()
    first = health()
    assert not {"storage", "uptime_seconds"} & set(first)
    cves = {"status": "ok", "total": 0, "counts": {}, "findings": []}
    posture = {
        "kind": "posture",
        "distro": "ubuntu",
        "schema_version": 1,
        "updates": {"status": "ok", "total": 0},
        "cves": cves,
        "firewall": {"status": "ok", "backend": "ufw", "active": True},
    }
    assert send(client, token, first) == 204
    assert send(client, token, posture) == 204
    row = await store.detail(host)
    assert row["health"] == first
    assert row["posture"] == posture
    assert await endpoints.agent_cves(host, row["posture_at"], row["posture"]) == cves
    assert await store.packages(host) is None
    # A filesystem at 95%, a failed systemd service and an unhealthy container; nothing is known of storage.
    assert await open_metrics(host) == ["server_container", "server_disk_percent", "server_service"]
    await silent_for(host, 30)
    healthy = health(mounts={"/": 20}, services={"sshd.service": "active"}, docker={"status": "ok", "total": 0})
    assert send(client, token, healthy) == 204
    assert await open_metrics(host) == []
    assert await volume_history(host, "/") == [20, 95]
    await silent_for(host, 6 * 60)
    assert await open_metrics(host) == ["server_agent_offline"]
    assert send(client, token, healthy) == 204
    assert await open_metrics(host) == []


def test_conditions_do_not_treat_unknown_docker_or_mounts_as_recovery():
    now = datetime.now(UTC)
    row = {
        "enrolled_at": now - timedelta(minutes=10),
        "last_seen_at": now,
        "health": health(mounts={"/": None}, docker={"status": "error"}, services={"a.service": "unknown"}),
    }
    assert endpoints.conditions(row, now) == {"server_agent_offline": (None, None)}
    assert set(endpoints.conditions({**row, "last_seen_at": None}, now)) == {"server_agent_offline"}


MD_OK = {"name": "md0", "state": "active", "read_only": False, "failed": 0, "spares": 0, "devices": 2, "working": 2}


def storage(md=None, zfs=None):
    return {
        "md": md or {"status": "ok", "total": 1, "arrays": [MD_OK]},
        "zfs": zfs or {"status": "unavailable"},
    }


def test_storage_condition_needs_every_read_before_clearing():
    now = datetime.now(UTC)
    row = {
        "enrolled_at": now - timedelta(days=1),
        "last_seen_at": now,
        "posture_at": now - timedelta(minutes=20),
        "posture": {"smart": {"status": "ok", "total": 1, "disks": [{"name": "/dev/sda", "health": "passed"}]}},
        "health": health(storage=storage()),
    }
    assert endpoints.conditions(row, now)["server_storage"] == (None, None)
    degraded = {**MD_OK, "working": 1, "failed": 1, "sync": "recovery", "progress": 12.5}
    message, value = endpoints.conditions(
        {**row, "health": health(storage=storage({"status": "ok", "total": 1, "arrays": [degraded]}))}, now
    )["server_storage"]
    assert message == "1 md array(s) degraded, failed or inactive" and value == 1
    pools = {
        "status": "ok",
        "total": 2,
        "pools": [{"name": "a", "health": "ONLINE"}, {"name": "b", "health": "FAULTED"}],
    }
    failing = {"status": "ok", "total": 1, "disks": [{"name": "/dev/sda", "health": "failing"}]}
    message, value = endpoints.conditions(
        {**row, "posture": {"smart": failing}, "health": health(storage=storage(zfs=pools))}, now
    )["server_storage"]
    assert message == "1 ZFS pool(s) not ONLINE; 1 disk(s) failing SMART health" and value == 2
    # Unknown reads: an old agent without storage, a failed zpool read, or a stale/absent SMART read.
    assert "server_storage" not in endpoints.conditions({**row, "health": health()}, now)
    assert "server_storage" not in endpoints.conditions(
        {**row, "health": health(storage=storage(zfs={"status": "error"}))}, now
    )
    assert "server_storage" not in endpoints.conditions({**row, "posture_at": now - timedelta(hours=3)}, now)
    assert "server_storage" not in endpoints.conditions({**row, "posture": {}}, now)
    # A stale posture never hides a degraded array reported by the heartbeat.
    stale = {**row, "posture_at": None, "health": health(storage=storage({"status": "ok", "arrays": [degraded]}))}
    assert endpoints.conditions(stale, now)["server_storage"][1] == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"storage": {"md": {"status": "ok"}, "zfs": {"status": "ok", "pools": [{"name": "a", "health": "SUSPENDED"}]}}},
        {"storage": {"md": {"status": "ok", "arrays": [{**MD_OK, "failed": -1}]}, "zfs": {"status": "unavailable"}}},
        {"storage": {"md": {"status": "ok", "extra": 1}, "zfs": {"status": "unavailable"}}},
        {"storage": {"md": {"status": "ok", "arrays": [MD_OK] * 33}, "zfs": {"status": "unavailable"}}},
    ],
)
def test_storage_readings_are_strictly_bounded(patch):
    with pytest.raises(ValueError):
        endpoints.HealthReport.model_validate_json(json.dumps(health(**patch)))


@pytest.mark.asyncio
async def test_storage_alert_opens_and_resolves_on_revoke(monkeypatch):
    group = await db.create_group("Linux storage")
    host = await db.add_host(group, "nas", "192.0.2.20")
    digest = hash_token("storage")
    assert await store.enroll(host, digest)
    healthy = health(
        mounts={"/": 20},
        services={"sshd.service": "active"},
        docker={"status": "ok", "total": 0},
        storage=storage({"status": "ok", "total": 1, "arrays": [{**MD_OK, "working": 1, "failed": 1}]}),
    )
    report = endpoints.HealthReport.model_validate_json(json.dumps(healthy)).model_dump(mode="json", exclude_none=True)
    assert await store.ingest(digest, report, [])
    posture = {
        "kind": "posture",
        "distro": "debian",
        "schema_version": 1,
        "source": "debian",
        "updates": {"status": "ok", "total": 0},
        "cves": {"status": "unsupported"},
        "firewall": {"status": "ok", "backend": "nftables", "input_policies": ["drop"]},
        "smart": {"status": "ok", "total": 1, "disks": [{"name": "/dev/sda", "health": "passed"}]},
    }
    assert await store.ingest(digest, endpoints.PostureReport.model_validate(posture).model_dump(mode="json"), [])
    rows = await store.evaluation_rows(host - 1)
    assert rows[0]["posture"]["smart"]["disks"] == [{"name": "/dev/sda", "health": "passed"}]
    await endpoints.evaluate_agents()
    keys = await db.list_open_monitoring_alert_keys(host, alert_type="server_agent")
    assert endpoints._alert_key(host, "server_storage") in keys
    import netcontrol.app as app_module

    monkeypatch.setattr(app_module, "APP_API_TOKEN", "general-test-credential")
    client = TestClient(app_module.app, base_url="https://testserver")
    revoked = client.delete(f"/api/admin/server-agents/{host}", headers={"X-API-Token": "general-test-credential"})
    assert revoked.status_code == 204
    assert await db.list_open_monitoring_alert_keys(host, alert_type="server_agent") == []


@pytest.mark.asyncio
async def test_agent_tokens_bind_metrics_and_reports_to_one_host(monkeypatch):
    import netcontrol.app as app_module

    group = await db.create_group("Linux")
    host = await db.add_host(group, "rocky", "192.0.2.1")
    other = await db.add_host(group, "ubuntu", "192.0.2.2")
    token, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    assert await store.enroll(host, digest)
    assert not await store.enroll(host, hash_token("different"))
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "general-test-credential")
    client = TestClient(app_module.app, base_url="https://testserver")
    headers = {"Authorization": "Bearer " + token}
    path = protocol.REPORT_PATH
    assert client.post(path, json=health()).status_code == 401
    assert client.post(path, json=health(), headers={"X-API-Token": "general-test-credential"}).status_code == 401
    plain = TestClient(app_module.app, base_url="http://testserver", follow_redirects=False)
    assert plain.post(path, json=health(), headers={**headers, "X-Forwarded-Proto": "https"}).status_code == 403
    assert client.post(path, json=health(host_id=other), headers=headers).status_code == 422
    assert client.post(path, json=health(cpu_percent=150), headers=headers).status_code == 422
    assert client.post(path, content=b" " * (protocol.MAX_REPORT_BYTES + 1), headers=headers).status_code == 413
    assert client.post(path, json=health(), headers=headers).status_code == 204
    assert client.post(path, json=health(), headers=headers).status_code == 429
    posture = {
        "kind": "posture",
        "distro": "rocky",
        "schema_version": 1,
        "source": "dnf",
        "updates": {"status": "ok", "total": 1, "packages": [{"name": "vim", "candidate": "9"}]},
        "cves": {"status": "unavailable"},
        "firewall": {"status": "ok", "backend": "firewalld", "active": True},
    }
    assert client.post(path, json=posture, headers=headers).status_code == 204
    assert client.post(path, json=posture, headers=headers).status_code == 429
    vals = await db.query_metric_samples("server_cpu_percent", [host])
    assert [v["value"] for v in vals] == [53.5]
    assert await db.query_metric_samples("server_cpu_percent", [other]) == []
    row = await store.detail(host)
    assert row["health"]["mounts"]["/data"] is None
    assert row["posture"]["updates"]["packages"] == [{"name": "vim", "candidate": "9"}]
    assert "token_hash" not in row
    assert await store.detail(other) is None
    assert client.get("/api/admin/server-agents", headers=headers).status_code in (401, 403)
    assert client.get("/api/admin/server-agents", headers={"X-API-Token": "general-test-credential"}).status_code == 200
    assert await store.rotate(host, hash_token("rotation"))
    assert client.post(path, json=health(), headers=headers).status_code == 401
    assert await store.revoke(host)
    assert not await store.authenticated(hash_token("rotation"))


@pytest.mark.asyncio
async def test_scheduled_alerts_are_deduplicated_and_clear_on_recovery():
    group = await db.create_group("Linux alerts")
    host = await db.add_host(group, "fedora", "192.0.2.8")
    digest = hash_token("alerts")
    assert await store.enroll(host, digest)
    assert await store.ingest(digest, health(), [])
    await endpoints.evaluate_agents()
    await endpoints.evaluate_agents()
    rows = await db.list_open_monitoring_alert_keys(host, alert_type="server_agent")
    assert len(rows) == 3
    healthy = health(mounts={"/": 20}, services={"sshd.service": "active"}, docker={"status": "ok", "total": 0})
    async with store.connection() as conn:
        await conn.execute(
            "UPDATE server_agents SET last_seen_at = NOW() - INTERVAL '6 minutes' WHERE host_id = ?", (host,)
        )
        await conn.commit()
    await endpoints.evaluate_agents()
    assert len(await db.list_open_monitoring_alert_keys(host, alert_type="server_agent")) == 4
    assert await store.ingest(digest, healthy, [])
    await endpoints.evaluate_agents()
    assert await db.list_open_monitoring_alert_keys(host, alert_type="server_agent") == []


INVENTORY = {
    "status": "ok",
    "manager": "dpkg",
    "total": 2,
    "rows": [
        ["libssl3", "3.0.15-1~deb12u1", "openssl", "3.0.15-1~deb12u1"],
        ["zlib1g", "1:1.2.13.dfsg-1", "zlib", "1:1.2.13.dfsg-1"],
    ],
}


def posture_report(**overrides):
    return {
        "kind": "posture",
        "distro": "debian",
        "schema_version": 1,
        "source": "debian",
        "release": "12",
        "codename": "bookworm",
        "kernel": "6.1.0-28-amd64",
        "updates": {"status": "ok", "total": 3, "reboot_required": True},
        "firewall": {"status": "ok", "backend": "ufw", "active": False},
        "packages": INVENTORY,
        **overrides,
    }


HUGE = int("9" * 400)  # an integer JSON and PostgreSQL keep and float() refuses


@pytest.mark.parametrize(
    "changes",
    [
        {"cves": {"status": "ok", "counts": {"critical": HUGE}}},
        {"cves": {"status": "ok", "counts": {"critical": -1}}},
        {"cves": {"status": "ok", "total": HUGE}},
        {"cves": {"status": "ok", "incomplete": HUGE}},
        {"cves": {"status": "ok", "advisory_total": HUGE}},
        {"cves": {"status": "ok", "counts": {f"level{n}": 1 for n in range(17)}}},
        {"updates": {"status": "ok", "total": HUGE}},
        {"image_cves": {"status": "ok", "total": HUGE}},
    ],
)
def test_reported_counts_are_bounded(changes):
    with pytest.raises(ValueError):
        endpoints._BODY.validate_json(json.dumps(posture_report(**changes)))


def test_container_counts_are_bounded():
    docker = health()["docker"]
    for patch in ({**docker, "total": HUGE}, {**docker, "containers": [{**docker["containers"][0], "restarts": HUGE}]}):
        with pytest.raises(ValueError):
            endpoints._BODY.validate_json(json.dumps(health(docker=patch)))


@pytest.mark.asyncio
async def test_one_agents_report_does_not_stop_the_pass_for_the_next_agent():
    """The pass walks the agents by host id: a stored report it cannot
    evaluate (here one from before the counts were bounded) is skipped."""
    group = await db.create_group("Linux fleet")
    first = await db.add_host(group, "srv-a", "192.0.2.41")
    second = await db.add_host(group, "srv-b", "192.0.2.42")
    assert first < second
    a, b = hash_token("agent-a"), hash_token("agent-b")
    assert await store.enroll(first, a)
    assert await store.enroll(second, b)
    assert await store.ingest(a, health(), [])
    assert await store.ingest(b, health(), [])
    stored = posture_report(cves={"status": "ok", "counts": {"critical": HUGE}})
    stored.pop("packages")  # an earlier agent: its own CVE check is the one evaluated
    assert await store.ingest(a, stored, [])

    await endpoints.evaluate_agents()

    assert await db.list_open_monitoring_alert_keys(first, alert_type="server_agent") == []
    assert len(await db.list_open_monitoring_alert_keys(second, alert_type="server_agent")) == 3


class Feed:
    """Stands in for netcontrol.integrations.os_cves (the feed worker's module)."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    async def want(self, *args):
        self.calls.append(("want", *args))

    async def assess(self, **kwargs):
        self.calls.append(
            ("assess", kwargs["distro"], kwargs["codename"], kwargs["kernel"], len(kwargs["packages"]["rows"]))
        )
        return self.answer


@pytest.fixture
def feed(monkeypatch):
    stub = Feed({"status": "ok", "total": 3, "counts": {"critical": 1, "high": 2}, "findings": [], "incomplete": 0})
    monkeypatch.setattr(endpoints.os_cves, "want", stub.want)
    monkeypatch.setattr(endpoints.os_cves, "assess", stub.assess)
    monkeypatch.setattr(endpoints.posture.os_cves, "want", stub.want)
    monkeypatch.setattr(endpoints.posture.os_cves, "assess", stub.assess)
    endpoints.posture._assessed.clear()
    return stub


def test_a_full_inventory_fits_the_report_limit():
    rows = [
        [f"lib{n:05d}-common-data", f"2:1.{n}.3+dfsg-1~deb12u1", f"src{n:05d}-project", f"2:1.{n}.3+dfsg-1~deb12u1"]
        for n in range(protocol.MAX_PACKAGES)
    ]
    report = posture_report(packages={"status": "ok", "manager": "dpkg", "total": 12_000, "rows": rows})
    body = json.dumps(report, separators=(",", ":"))
    assert len(body) < protocol.MAX_REPORT_BYTES
    assert len(endpoints.PostureReport.model_validate_json(body).packages.rows) == protocol.MAX_PACKAGES


@pytest.mark.asyncio
async def test_inventory_is_stored_apart_and_assessed_by_plexus(monkeypatch, feed):
    import netcontrol.app as app_module

    group = await db.create_group("Linux inventory")
    host = await db.add_host(group, "debian-a", "192.0.2.30")
    token, digest, _ = generate_token(protocol.TOKEN_PREFIX)
    assert await store.enroll(host, digest)
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "general-test-credential")
    client = TestClient(app_module.app, base_url="https://testserver")
    sent = client.post(protocol.REPORT_PATH, json=posture_report(), headers={"Authorization": "Bearer " + token})
    assert sent.status_code == 204
    assert feed.calls == [("want", "debian", "12", "bookworm")]
    # Only the CVE assessment loads the rows; the posture keeps the count.
    assert (await store.packages(host))["rows"] == INVENTORY["rows"]
    assert (await store.detail(host))["posture"]["packages"] == {"status": "ok", "manager": "dpkg", "total": 2}
    admin = {"X-API-Token": "general-test-credential"}
    detail = client.get(f"/api/admin/server-agents/{host}", headers=admin).json()
    assert detail["posture"]["cves"]["counts"] == {"critical": 1, "high": 2}
    assert detail["posture"]["packages"] == {"status": "ok", "manager": "dpkg", "total": 2}
    assert "libssl3" not in json.dumps(detail)
    assert "libssl3" not in client.get("/api/admin/server-agents", headers=admin).text
    assert ("assess", "debian", "bookworm", "6.1.0-28-amd64", 2) in feed.calls


@pytest.mark.asyncio
async def test_an_earlier_agent_keeps_its_own_cve_check(feed):
    group = await db.create_group("Linux legacy")
    host = await db.add_host(group, "legacy", "192.0.2.31")
    digest = hash_token("legacy")
    assert await store.enroll(host, digest)
    legacy = posture_report(cves={"status": "ok", "total": 1, "counts": {"high": 1}, "findings": []})
    for key in ("packages", "release", "codename", "kernel"):
        legacy.pop(key)
    report = endpoints.PostureReport.model_validate_json(json.dumps(legacy)).model_dump(mode="json", exclude_none=True)
    assert await store.ingest(digest, report, [])
    row = await store.detail(host)
    assert await endpoints.agent_cves(host, row["posture_at"], row["posture"]) == legacy["cves"]
    assert await store.packages(host) is None
    assert feed.calls == []


def test_posture_conditions_never_clear_on_an_unknown_assessment():
    cves = endpoints.posture.cve_conditions
    assert cves({"status": "ok", "counts": {"critical": 2, "low": 9}}) == {
        "server_cves_critical": ("2 critical package CVE(s) on the host", 2.0),
        "server_cves_high": (None, None),
    }
    for unknown in ({"status": "error"}, {"status": "unavailable"}, None):
        assert cves(unknown) == {}
    assert cves({"status": "unsupported"}) == {"server_cves_critical": (None, None), "server_cves_high": (None, None)}
    wall = endpoints.posture.firewall_condition
    assert wall({"status": "ok", "backend": "firewalld", "active": False})[0] == "The firewalld firewall is inactive"
    assert (
        wall({"status": "ok", "active": True, "incoming": "allow"}, "ufw")[0]
        == "The ufw firewall allows incoming traffic by default"
    )
    assert wall({"status": "ok", "backend": "nftables", "input_policies": ["accept"]}) == (None, None)
    assert wall({"status": "unavailable"}) == (None, None)
    assert wall({"status": "error"}) is None and wall(None) is None


async def open_alerts(host):
    async with store.connection(read_only=True) as conn:
        cursor = await conn.execute(
            "SELECT metric, severity FROM monitoring_alerts WHERE host_id = ? AND acknowledged = 0 ORDER BY metric",
            (host,),
        )
        return [tuple(row) for row in await cursor.fetchall()]


@pytest.mark.asyncio
async def test_posture_alerts_and_history_follow_the_server_assessment(feed):
    group = await db.create_group("Linux posture")
    host = await db.add_host(group, "debian-b", "192.0.2.32")
    digest = hash_token("posture")
    assert await store.enroll(host, digest)
    healthy = health(mounts={"/": 20}, services={"sshd.service": "active"}, docker={"status": "ok", "total": 0})
    assert await store.ingest(digest, healthy, [])
    report = endpoints.PostureReport.model_validate_json(json.dumps(posture_report())).model_dump(
        mode="json", exclude_none=True
    )
    assert await store.ingest(digest, report, [])
    await endpoints.evaluate_agents()
    await endpoints.evaluate_agents()
    assert await open_alerts(host) == [
        ("server_cves_critical", "critical"),
        ("server_cves_high", "warning"),
        ("server_firewall", "warning"),
    ]
    # One set of history samples per report, timed at the report, however often it is evaluated.
    assert [s["value"] for s in await db.query_metric_samples("server_cves_critical", [host])] == [1]
    assert [s["value"] for s in await db.query_metric_samples("server_updates_pending", [host])] == [3]
    assert [s["value"] for s in await db.query_metric_samples("server_firewall_active", [host])] == [0]
    # A stale feed (error) is not a clear.
    feed.answer = {"status": "error"}
    endpoints.posture._assessed.clear()
    await endpoints.evaluate_agents()
    assert len(await open_alerts(host)) == 3
    feed.answer = {"status": "ok", "total": 0, "counts": {}, "findings": []}
    endpoints.posture._assessed.clear()
    await endpoints.evaluate_agents()
    assert await open_alerts(host) == [("server_firewall", "warning")]
    # A stale posture report neither raises nor clears.
    async with store.connection() as conn:
        await conn.execute(
            "UPDATE server_agents SET posture_at = NOW() - INTERVAL '3 hours' WHERE host_id = ?", (host,)
        )
        await conn.commit()
    await endpoints.evaluate_agents()
    assert await open_alerts(host) == [("server_firewall", "warning")]


@pytest.mark.asyncio
async def test_local_report_alerts_and_history_on_the_linked_host(monkeypatch, tmp_path, feed):
    import netcontrol.app as app_module
    from netcontrol import ubuntu_host_monitor as collector

    group = await db.create_group("Plexus server")
    host = await db.add_host(group, "plexus", "192.0.2.40")
    monkeypatch.setenv("APP_HOST_MONITOR_DIR", str(tmp_path))
    local = endpoints.posture
    # Not linked to an inventory host: nothing is kept.
    await local.evaluate_host_monitor()
    assert await open_alerts(host) == []
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "general-test-credential")
    client = TestClient(app_module.app, base_url="https://testserver")
    admin = {"X-API-Token": "general-test-credential"}
    assert client.put("/api/admin/host-monitor/settings", json={"host_id": 999_999}, headers=admin).status_code == 404
    linked = client.put("/api/admin/host-monitor/settings", json={"host_id": host}, headers=admin)
    assert linked.json() == {"host_id": host, "hostname": "plexus"}
    assert client.get("/api/admin/host-monitor/settings", headers=admin).json()["host_id"] == host
    await local.evaluate_host_monitor()
    assert await open_alerts(host) == [("host_monitor_report", "warning")]  # configured, no report yet
    container = {
        "id": "c" * 64,
        "name": "web",
        "image": "web",
        "image_id": "sha256:" + "d" * 64,
        "state": "running",
        "health": "unhealthy",
        "restarts": 3,
    }
    report = {
        "schema_version": 1,
        "distro": "ubuntu",
        "release": "24.04",
        "codename": "noble",
        "kernel": "6.8.0-50-generic",
        "supported": True,
        "checks": {
            "updates": {"status": "ok", "total": 4, "reboot_required": False},
            "ufw": {"status": "ok", "active": True, "incoming": "allow"},
            "docker": {"status": "ok", "total": 1, "containers": [container]},
        },
        "packages": INVENTORY,
        "collected_at": datetime.now(UTC).isoformat(),
    }
    collector.publish(tmp_path, report)
    for _ in range(2):
        await local.evaluate_host_monitor()
    assert await open_alerts(host) == [
        ("server_container", "warning"),
        ("server_cves_critical", "critical"),
        ("server_cves_high", "warning"),
        ("server_firewall", "warning"),
    ]
    samples = await db.query_metric_samples("server_containers_unhealthy", [host])
    assert [s["value"] for s in samples] == [1]
    assert [s["value"] for s in await db.query_metric_samples("server_cves_high", [host])] == [2]
    # A stale report raises its own warning and keeps the others as they were.
    collector.publish(tmp_path, {**report, "collected_at": (datetime.now(UTC) - timedelta(hours=3)).isoformat()})
    await local.evaluate_host_monitor()
    assert len(await open_alerts(host)) == 5
    # Unlinking resolves everything the local report raised.
    assert client.put("/api/admin/host-monitor/settings", json={"host_id": None}, headers=admin).status_code == 200
    assert await open_alerts(host) == []
    await local.evaluate_host_monitor()
    assert await open_alerts(host) == []


# ── Windows security posture: updates, restart, firewall profiles, Microsoft Defender ──

# The report the Windows agent's own tests (tests/windows_agent, Pester) prove it builds.
WINDOWS_POSTURE = Path(__file__).parent / "windows_agent" / "posture-report.json"
DEFENDER_OK = {
    "status": "ok",
    "mode": "active",
    "antivirus_enabled": True,
    "realtime_enabled": True,
    "signature_age_days": 1,
}


def windows_posture(**overrides):
    report = {**json.loads(WINDOWS_POSTURE.read_text(encoding="utf-8")), **overrides}
    return {key: value for key, value in report.items() if value is not None}


@pytest.mark.asyncio
async def test_agent_list_prefers_health_os_and_falls_back_to_posture(monkeypatch):
    import netcontrol.app as app_module

    client = agent_client()
    both, both_token = await enrolled("both-os", "192.0.2.41")
    posture_only, posture_token = await enrolled("posture-os", "192.0.2.42")
    legacy, legacy_token = await enrolled("legacy-os", "192.0.2.43")
    pending, _ = await enrolled("pending-os", "192.0.2.44")
    health_only, health_token = await enrolled("health-os", "192.0.2.45")

    assert send(client, both_token, windows_health()) == 204
    # A later posture report must not override either field from health.
    assert send(client, both_token, posture_report(packages=None)) == 204
    assert send(client, posture_token, windows_posture(release="2019", packages=None)) == 204
    assert send(client, legacy_token, posture_report(release=None, packages=None)) == 204
    assert send(client, health_token, health()) == 204

    monkeypatch.setattr(app_module, "APP_API_TOKEN", "general-test-credential")
    response = client.get("/api/admin/server-agents", headers={"X-API-Token": "general-test-credential"})
    assert response.status_code == 200
    systems = {row["host_id"]: (row["distro"], row["release"]) for row in response.json()["agents"]}
    assert systems[both] == ("windows", "2022")
    assert systems[health_only] == ("rocky", "9.9")
    assert systems[posture_only] == ("windows", "2019")
    assert systems[legacy] == ("debian", None)
    assert systems[pending] == (None, None)


def profiles(**changes):
    """A Windows firewall read. Each profile is on, blocks incoming traffic and
    is in use unless changed: ``name=(enabled, inbound, connected)``."""
    rows = {name: (True, "block", True) for name in ("domain", "private", "public")} | changes
    return {
        "status": "ok",
        "backend": "windows",
        "profiles": [
            {"name": name, "enabled": enabled, "inbound": inbound, "connected": connected}
            for name, (enabled, inbound, connected) in rows.items()
        ],
    }


def stored(report):
    """The report as the server keeps it after accepting it."""
    return endpoints._BODY.validate_json(json.dumps(report)).model_dump(mode="json", exclude_none=True)


def history(report):
    kept = stored(report)
    samples = endpoints.posture.posture_samples(
        "agent",
        cves={"status": "unavailable"},
        updates=kept["updates"],
        firewall=kept["firewall"],
        docker={"status": "unavailable"},
        defender=kept.get("defender"),
    )
    return {metric: value for metric, _, value in samples}


def test_windows_posture_report_is_valid_and_each_reading_is_kept():
    report = endpoints._BODY.validate_json(WINDOWS_POSTURE.read_bytes())
    assert isinstance(report, endpoints.PostureReport)
    assert (report.distro, report.source, report.release) == ("windows", "windows", "2022")
    # The exact build and the installed updates: what Plexus judges for known vulnerabilities.
    assert report.kernel == "10.0.20348.2227"
    assert report.packages.model_dump() == {
        "status": "ok",
        "manager": "windows",
        "total": 2,
        "rows": [["KB5099000"], ["KB5099002"]],
    }
    assert (report.updates.status, report.updates.total, report.updates.reboot_required) == ("ok", 2, True)
    assert [update.name for update in report.updates.packages] == ["KB5099001", "Example Driver Update"]
    assert report.updates.indexes_refreshed_at == datetime(2026, 1, 3, 11, tzinfo=UTC)
    assert [(p.name, p.enabled, p.inbound, p.connected) for p in report.firewall.profiles] == [
        ("domain", True, "block", True),
        ("private", True, "block", False),
        ("public", False, "allow", False),
    ]
    assert report.defender.model_dump() == DEFENDER_OK
    kept = stored(windows_posture())
    assert kept["unattended"] == {"status": "ok", "configured": True}
    # The public profile is off and open, but no connected network uses it.
    assert endpoints.posture.firewall_condition(kept["firewall"]) == (None, None)
    assert endpoints.posture.defender_condition(kept["defender"]) == (None, None)
    assert history(windows_posture()) == {
        "server_updates_pending": 2.0,
        "server_reboot_required": 1.0,
        "server_firewall_active": 1.0,
        "server_defender_protected": 1.0,
        "server_defender_signature_age_days": 1.0,
    }


@pytest.mark.parametrize("check", [{"status": "ok", "configured": False}, {"status": "error"}, None])
def test_automatic_update_reading_preserves_false_failure_and_older_reports(check):
    for report in (windows_posture(unattended=None), posture_report()):
        if check is not None:
            report["unattended"] = check
        kept = stored(report)
        if check is None:
            assert "unattended" not in kept
        else:
            assert kept["unattended"] == check


@pytest.mark.parametrize(
    ("updates", "pending", "restart"),
    [
        ({"status": "ok", "total": 0, "packages": [], "reboot_required": False}, 0.0, 0.0),
        ({"status": "ok", "total": 14, "reboot_required": True}, 14.0, 1.0),
        # The last search is too old for a count: the restart is known, the count is not.
        ({"status": "ok", "reboot_required": True, "indexes_refreshed_at": "2025-11-01T00:00:00Z"}, None, 1.0),
        # The restart could not be read: no value, never "no restart needed".
        ({"status": "ok", "total": 3}, 3.0, None),
        ({"status": "error"}, None, None),  # the search failed
        ({"status": "unavailable"}, None, None),  # Windows Update is disabled
    ],
)
def test_windows_updates_and_restart_are_kept_only_when_read(updates, pending, restart):
    samples = history(windows_posture(updates=updates))
    assert samples.get("server_updates_pending") == pending
    assert samples.get("server_reboot_required") == restart


@pytest.mark.parametrize(
    ("check", "expected", "active"),
    [
        (profiles(), (None, None), True),
        (profiles(public=(False, "block", True)), ("Windows Firewall is off for the public profile(s)", 1.0), False),
        (
            profiles(private=(True, "allow", True)),
            ("Windows Firewall allows incoming traffic by default for the private profile(s)", 1.0),
            True,
        ),
        (
            profiles(domain=(False, "block", True), public=(True, "allow", True)),
            (
                "Windows Firewall is off for the domain profile(s); "
                "Windows Firewall allows incoming traffic by default for the public profile(s)",
                2.0,
            ),
            False,
        ),
        (profiles(public=(False, "allow", True)), None, False),  # one profile, both problems: checked below
        # A profile no connected network uses is not judged, whatever it reads.
        (profiles(public=(False, "allow", False)), (None, None), True),
        (profiles(public=(None, None, False)), (None, None), True),
        # No connected network, or the networks could not be read: all three are judged.
        (
            profiles(domain=(True, "block", False), private=(True, "block", False), public=(False, "block", False)),
            ("Windows Firewall is off for the public profile(s)", 1.0),
            False,
        ),
        (
            profiles(domain=(True, "block", None), private=(False, "block", None), public=(True, "block", None)),
            ("Windows Firewall is off for the private profile(s)", 1.0),
            False,
        ),
        (
            profiles(domain=(True, "block", True), private=(True, "block", None), public=(False, "block", False)),
            ("Windows Firewall is off for the public profile(s)", 1.0),
            False,
        ),
        # A value the agent could not read is unknown: it neither raises nor clears.
        (profiles(public=(None, "block", True)), None, None),
        (profiles(public=(True, None, True)), None, None),
        (profiles(domain=(None, None, None), private=(None, None, None), public=(None, None, None)), None, None),
        # A known problem is raised even when another profile could not be read.
        (
            profiles(domain=(False, "block", True), public=(None, None, True)),
            ("Windows Firewall is off for the domain profile(s)", 1.0),
            False,
        ),
        ({"status": "error", "backend": "windows"}, None, None),
        ({"status": "error"}, None, None),
        ({"status": "unavailable", "backend": "windows"}, (None, None), None),
    ],
)
def test_windows_firewall_is_judged_from_each_profile_in_use(check, expected, active):
    kept = stored(windows_posture(firewall=check))["firewall"]
    condition = endpoints.posture.firewall_condition(kept)
    if expected is None and check.get("status") == "ok" and active is False:
        assert condition is not None and condition[1] == 1.0  # off and open is still one profile
        assert "is off for the public" in condition[0] and "by default for the public" in condition[0]
    else:
        assert condition == expected
    assert endpoints.posture.firewall_active(kept) is active
    assert history(windows_posture(firewall=check)).get("server_firewall_active") == (
        None if active is None else float(active)
    )


@pytest.mark.parametrize(
    ("check", "expected", "protected"),
    [
        (DEFENDER_OK, (None, None), 1.0),
        ({**DEFENDER_OK, "signature_age_days": protocol.DEFENDER_SIGNATURE_DAYS}, (None, None), 1.0),
        (
            {**DEFENDER_OK, "signature_age_days": protocol.DEFENDER_SIGNATURE_DAYS + 1},
            ("Microsoft Defender definitions are 8 days old", 1.0),
            0.0,
        ),
        (
            {**DEFENDER_OK, "realtime_enabled": False},
            ("Microsoft Defender real-time protection is off", 1.0),
            0.0,
        ),
        (
            {**DEFENDER_OK, "antivirus_enabled": False, "signature_age_days": 30},
            ("Microsoft Defender antivirus is off; Microsoft Defender definitions are 30 days old", 2.0),
            0.0,
        ),
        ({"status": "ok", "mode": "off"}, ("Microsoft Defender is not running", 1.0), 0.0),
        # Passive: another product is the antivirus. Nothing of Defender's own is judged or charted.
        (
            {"status": "ok", "mode": "passive", "antivirus_enabled": False, "realtime_enabled": False},
            (None, None),
            None,
        ),
        # An unknown mode could be passive. Even an explicit Off neither raises nor clears an alert.
        ({**DEFENDER_OK, "mode": None}, None, None),
        ({**DEFENDER_OK, "mode": None, "antivirus_enabled": False}, None, None),
        ({**DEFENDER_OK, "mode": None, "realtime_enabled": False}, None, None),
        ({"status": "ok", "antivirus_enabled": False, "realtime_enabled": False}, None, None),
        # Values the agent could not read: unknown, never protected.
        ({**DEFENDER_OK, "antivirus_enabled": None}, None, None),
        ({**DEFENDER_OK, "realtime_enabled": None}, None, None),
        ({**DEFENDER_OK, "signature_age_days": None}, None, None),
        # In active mode a known problem is raised even when another value could not be read.
        (
            {**DEFENDER_OK, "realtime_enabled": False, "signature_age_days": None},
            ("Microsoft Defender real-time protection is off", 1.0),
            0.0,
        ),
        ({"status": "error"}, None, None),
        ({"status": "unavailable"}, (None, None), None),  # not installed: nothing to watch
        (None, None, None),  # a Linux agent, or a Windows agent of the release before
    ],
)
def test_windows_defender_state_raises_clears_or_stays_unknown(check, expected, protected):
    report = windows_posture(defender=check)
    kept = stored(report).get("defender")
    assert (kept is None) == (check is None)
    assert endpoints.posture.defender_condition(kept) == expected
    conditions = endpoints.posture.posture_conditions({"status": "unavailable"}, profiles(), kept)
    assert ("server_defender" in conditions) == (expected is not None)
    samples = history(report)
    assert samples.get("server_defender_protected") == protected
    age = (check or {}).get("signature_age_days")
    known = check is not None and check.get("mode") == "active" and age is not None
    assert samples.get("server_defender_signature_age_days") == (float(age) if known else None)


@pytest.mark.parametrize(
    "change",
    [
        {"source": "windowz"},
        # A completed Windows firewall read names its three profiles once each and gives no verdict of its own.
        {"firewall": {"status": "ok", "backend": "windows"}},
        {"firewall": {"status": "ok", "backend": "windows", "active": True, "incoming": "deny"}},
        {"firewall": {**profiles(), "profiles": profiles()["profiles"][:2]}},
        {"firewall": {**profiles(), "profiles": [profiles()["profiles"][0]] * 3}},
        {"firewall": {**profiles(), "profiles": profiles()["profiles"] * 2}},
        {"firewall": {**profiles(), "active": True}},
        {"firewall": {**profiles(), "incoming": "deny"}},
        {"firewall": {**profiles(), "backend": "ufw"}},
        {"firewall": profiles(public=("yes", "block", True))},
        {"firewall": profiles(public=(1, "block", True))},
        {"firewall": profiles(public=(True, "deny", True))},
        {"firewall": profiles(public=(True, "block", "yes"))},
        {"firewall": {**profiles(), "profiles": [{**row, "rules": 4} for row in profiles()["profiles"]]}},
        {"firewall": {**profiles(), "profiles": [{**row, "name": row["name"].title()} for row in profiles()["profiles"]]}},
        {"defender": {**DEFENDER_OK, "status": "healthy"}},
        {"defender": {**DEFENDER_OK, "mode": "on"}},
        {"defender": {**DEFENDER_OK, "realtime_enabled": "true"}},
        {"defender": {**DEFENDER_OK, "signature_age_days": -1}},
        {"defender": {**DEFENDER_OK, "signature_age_days": 1.5}},
        {"defender": {**DEFENDER_OK, "signature_age_days": 4294967295}},
        {"defender": {**DEFENDER_OK, "engine": "1.1"}},
        {"defender": {}},
        {"updates": {"status": "ok", "total": -1}},
        # Installed updates are one number a row, with their count.
        {"packages": {"status": "ok", "manager": "windows", "total": 1, "rows": [["KB5099000", "2026-01-01"]]}},
        {"packages": {"status": "ok", "manager": "windows", "rows": [["KB5099000"]]}},
        {"packages": {"status": "ok", "manager": "dpkg", "total": 1, "rows": [["KB5099000"]]}},
        {"updates": {"status": "ok", "total": 1, "packages": [{"name": "KB5099001", "candidate": "Example Update"}] * 201}},
    ],
)
def test_a_malformed_windows_posture_report_is_refused(change):
    endpoints._BODY.validate_json(json.dumps(windows_posture()))
    with pytest.raises(ValidationError):
        endpoints._BODY.validate_json(json.dumps(windows_posture(**change)))


async def posture_sent(host, seconds):
    """Date the stored posture report: past 15 minutes the next one is accepted, past two hours it is stale."""
    async with store.connection() as conn:
        await conn.execute(
            """UPDATE server_agents SET posture_at = NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION))
               WHERE host_id = ?""",
            (seconds, host),
        )
        await conn.commit()


async def posture_history(host, metric):
    return sorted(row["value"] for row in await db.query_metric_samples(metric, [host]))


@pytest.mark.asyncio
async def test_windows_posture_alerts_history_and_a_stale_or_failed_report():
    host, token = await enrolled("win-posture", "192.0.2.41")
    client = agent_client()
    assert send(client, token, windows_health(**WINDOWS_OK)) == 204
    assert await open_metrics(host) == []  # no posture report yet: nothing is raised and nothing is clean
    exposed = windows_posture(
        firewall=profiles(public=(False, "allow", True)),
        defender={**DEFENDER_OK, "realtime_enabled": False, "signature_age_days": 30},
    )
    protected = windows_posture(firewall=profiles(), defender=DEFENDER_OK)
    assert send(client, token, exposed) == 204
    assert await open_metrics(host) == ["server_defender", "server_firewall"]
    assert await open_metrics(host) == ["server_defender", "server_firewall"]  # one alert each, not one a pass
    assert await open_alerts(host) == [("server_defender", "warning"), ("server_firewall", "warning")]
    row = await store.detail(host)
    # The readings are shown as sent; with Microsoft's data not downloaded the build is not assessed, which is not "none found".
    assert row["posture"]["firewall"]["profiles"][2] == {
        "name": "public",
        "enabled": False,
        "inbound": "allow",
        "connected": True,
    }
    assert row["posture"]["defender"]["signature_age_days"] == 30
    assert row["posture"]["updates"]["reboot_required"] is True
    assert await endpoints.agent_cves(host, row["posture_at"], row["posture"]) == {"status": "unavailable"}
    # A clean report sent too soon is refused and clears nothing.
    assert send(client, token, protected) == 429
    assert await open_metrics(host) == ["server_defender", "server_firewall"]
    # Reports whose readings failed, could not be read or are missing clear nothing either.
    for firewall, defender in (
        ({"status": "error"}, {"status": "error"}),
        (profiles(public=(None, None, True)), {**DEFENDER_OK, "realtime_enabled": None}),
        (profiles(public=(True, None, True)), {**DEFENDER_OK, "mode": None}),
        ({"status": "error", "backend": "windows"}, None),
    ):
        await posture_sent(host, 1000)
        assert send(client, token, windows_posture(firewall=firewall, defender=defender)) == 204
        assert await open_metrics(host) == ["server_defender", "server_firewall"]
    # A clean report that is already stale clears nothing; once it is current, both resolve.
    await posture_sent(host, 1000)
    assert send(client, token, protected) == 204
    await posture_sent(host, 3 * 3600)
    assert await open_metrics(host) == ["server_defender", "server_firewall"]
    await posture_sent(host, 60)
    assert await open_metrics(host) == []
    # A stale report raises nothing and leaves no history.
    await posture_sent(host, 1000)
    assert send(client, token, exposed) == 204
    await posture_sent(host, 3 * 3600)
    assert await open_metrics(host) == []
    # History: one sample for each completed reading of each current report, none for a failed or unread one.
    assert await posture_history(host, "server_firewall_active") == [0.0, 1.0]
    assert await posture_history(host, "server_defender_protected") == [0.0, 1.0]
    assert await posture_history(host, "server_defender_signature_age_days") == [1.0, 1.0, 30.0]
    assert await posture_history(host, "server_updates_pending") == [2.0] * 6
    assert await posture_history(host, "server_reboot_required") == [1.0] * 6
    # Without a heartbeat the server is offline; the posture alerts stay as they were.
    await posture_sent(host, 60)
    assert await open_metrics(host) == ["server_defender", "server_firewall"]
    await silent_for(host, 6 * 60)
    assert await open_metrics(host) == ["server_agent_offline", "server_defender", "server_firewall"]


# Windows log events: off until the agent's configuration names some, then sent in the health report.


def windows_event(record, event_id=7031, **changes):
    return {
        "record": record,
        "id": event_id,
        "level": "error",
        "provider": "Service Control Manager",
        "time": f"2026-01-03T11:{record % 60:02d}:00.000000Z",
        "message": f"The Example service terminated unexpectedly (occurrence {record}).",
        **changes,
    }


def event_log(*records, log="System", last=None, dropped=0, items=None):
    items = [windows_event(record) for record in records] if items is None else items
    return {"log": log, "status": "ok", "last": last or max(records, default=0), "dropped": dropped, "items": items}


def with_events(*logs):
    return windows_health(**WINDOWS_OK, events={"logs": list(logs)})


async def stored_events(host):
    """The host's rows of Monitoring > Events, oldest first."""
    rows = await db.get_trap_syslog_events(host_id=host, limit=1000)
    return [(row["event_type"], row["transport"], row["severity"], row["message"]) for row in reversed(rows)]


async def cursor(host):
    async with store.connection(read_only=True) as conn:
        found = await conn.execute("SELECT events_json FROM server_agents WHERE host_id = ?", (host,))
        value = (await found.fetchone())["events_json"]
    return json.loads(value) if value else None


@pytest.mark.asyncio
async def test_windows_events_are_off_until_chosen():
    host, token = await enrolled("win-events-off", "192.0.2.61")
    # The report of an agent whose configuration names no event has no events part.
    assert "events" not in windows_health()
    assert send(agent_client(), token, windows_health(**WINDOWS_OK)) == 204
    assert await stored_events(host) == []
    assert await cursor(host) is None
    assert "events" not in (await store.detail(host))["health"]
    # A Linux report cannot carry them.
    with pytest.raises(ValidationError):
        endpoints._BODY.validate_python(health(events={"logs": []}))


@pytest.mark.asyncio
async def test_a_chosen_windows_event_is_shown_with_the_other_events():
    host, token = await enrolled("win-events", "192.0.2.62")
    security = event_log(
        log="Security",
        items=[
            windows_event(
                9, 4625, level="audit_failure", provider="Microsoft-Windows-Security-Auditing", message="Logon\r\n\tfailed."
            )
        ],
        last=9,
    )
    report = with_events(event_log(41, 42), security, {"log": "Application", "status": "error"})
    assert send(agent_client(), token, report) == 204
    assert await stored_events(host) == [
        (
            "syslog",
            protocol.EVENT_TRANSPORT,
            "warning",
            "WinEvent-System[7031]: Service Control Manager: The Example service terminated unexpectedly "
            "(occurrence 41). (logged 2026-01-03T11:41:00.000000Z)",
        ),
        (
            "syslog",
            protocol.EVENT_TRANSPORT,
            "warning",
            "WinEvent-System[7031]: Service Control Manager: The Example service terminated unexpectedly "
            "(occurrence 42). (logged 2026-01-03T11:42:00.000000Z)",
        ),
        (
            "syslog",
            protocol.EVENT_TRANSPORT,
            "warning",
            "WinEvent-Security[4625]: Microsoft-Windows-Security-Auditing: Logon failed. "
            "(logged 2026-01-03T11:09:00.000000Z)",
        ),
    ]
    # The event list finds them by the host and by their text; the event's source is the host's address.
    (found,) = await db.get_trap_syslog_events(host_id=host, search="WinEvent-Security[4625]")
    assert found["source_ip"] == "192.0.2.62"
    # The agent's stored report keeps the counts, not the events; the log that was not read says so.
    assert (await store.detail(host))["health"]["events"] == {
        "logs": [
            {"log": "System", "status": "ok", "last": 42, "dropped": 0, "sent": 2},
            {"log": "Security", "status": "ok", "last": 9, "dropped": 0, "sent": 1},
            {"log": "Application", "status": "error"},
        ]
    }
    assert sorted(await cursor(host)) == ["Security", "System"]  # a log that was not read keeps no place


@pytest.mark.parametrize(
    "logs",
    [
        [event_log(*range(1, protocol.MAX_EVENTS + 2))],  # more events of a log than a report may carry
        [event_log(1, dropped=3)],  # events left out below the limit
        [event_log(2, 1)],  # not oldest first
        [event_log(1, 1)],  # one event twice
        [event_log(5, last=4)],  # an event past the record read to
        [event_log(1), event_log(2)],  # a log twice
        [event_log(1, log="Setup")],  # a log that cannot be chosen
        [event_log(items=[windows_event(1, message="x" * (protocol.MAX_EVENT_MESSAGE + 1))], last=1)],
        [event_log(items=[windows_event(1, time="2026-13-03T11:00:00.000000Z")], last=1)],
        [event_log(items=[windows_event(1, time="yesterday")], last=1)],
        [event_log(items=[windows_event(1, level="fatal")], last=1)],
        [event_log(items=[windows_event(1, 70000)], last=1)],
        [{"log": "System", "status": "error", "items": []}],
    ],
)
def test_a_windows_event_report_past_its_limits_is_refused(logs):
    with pytest.raises(ValidationError):
        endpoints._BODY.validate_python(with_events(*logs))


@pytest.mark.asyncio
async def test_windows_events_past_the_limit_are_counted_and_said():
    host, token = await enrolled("win-events-limit", "192.0.2.63")
    full = event_log(*range(1, protocol.MAX_EVENTS + 1), last=protocol.MAX_EVENTS + 37, dropped=37)
    assert endpoints._BODY.validate_python(with_events(full)).events.logs[0].dropped == 37
    assert send(agent_client(), token, with_events(full)) == 204
    rows = await stored_events(host)
    assert len(rows) == protocol.MAX_EVENTS + 1
    assert rows[-1] == (
        "syslog",
        protocol.EVENT_TRANSPORT,
        "warning",
        f"WinEvent-System: 37 chosen event(s) were not sent: the agent sends at most {protocol.MAX_EVENTS} "
        "of one log in a report",
    )
    assert (await store.detail(host))["health"]["events"]["logs"][0] == {
        "log": "System",
        "status": "ok",
        "last": protocol.MAX_EVENTS + 37,
        "dropped": 37,
        "sent": protocol.MAX_EVENTS,
    }
    # The dropped events are not sent later: the next report starts after the record this one read to.
    assert (await cursor(host))["System"]["record"] == protocol.MAX_EVENTS + 37


@pytest.mark.asyncio
async def test_a_repeated_windows_event_report_stores_nothing_twice_and_loses_nothing():
    host, token = await enrolled("win-events-repeat", "192.0.2.64")
    client = agent_client()
    first = with_events(event_log(*range(1, protocol.MAX_EVENTS + 1), last=protocol.MAX_EVENTS + 5, dropped=5))
    assert send(client, token, first) == 204
    count = len(await stored_events(host))
    assert count == protocol.MAX_EVENTS + 1
    # Sent too soon, the report is refused whole: no event is stored and no place is moved.
    newer = with_events(event_log(200, 201, last=201))
    assert send(client, token, newer) == 429
    assert len(await stored_events(host)) == count and (await cursor(host))["System"]["record"] == 105
    # The agent restarted before it kept its place and sends the same report again:
    # accepted as a check-in, no event and no count of dropped events a second time.
    await silent_for(host, 30)
    assert send(client, token, first) == 204
    assert len(await stored_events(host)) == count
    # A report that overlaps the stored ones adds only what is new.
    await silent_for(host, 30)
    assert send(client, token, with_events(event_log(100, 200, 201, last=201))) == 204
    rows = await stored_events(host)
    assert len(rows) == count + 2
    assert ["(occurrence 200)" in rows[-2][3], "(occurrence 201)" in rows[-1][3]] == [True, True]
    # A log that could not be read this time keeps its place, and the next read goes on from it.
    await silent_for(host, 30)
    assert send(client, token, with_events({"log": "System", "status": "error"})) == 204
    assert (await cursor(host))["System"]["record"] == 201
    await silent_for(host, 30)
    assert send(client, token, with_events(event_log(201, 202, last=202))) == 204
    assert len(await stored_events(host)) == count + 3
    # A cleared log numbers its records again: its events are new by their time, once.
    cleared = with_events(
        event_log(
            items=[
                windows_event(1, time="2026-01-03T10:00:00.000000Z"),  # older than what is stored: seen before
                windows_event(2, time="2026-01-04T08:00:00.000000Z"),
            ],
            last=2,
        )
    )
    for _ in range(2):
        await silent_for(host, 30)
        assert send(client, token, cleared) == 204
        assert len(await stored_events(host)) == count + 4
    assert (await cursor(host))["System"]["record"] == 2
    # Another agent's events are its own: the same record numbers on a second host are stored.
    other, other_token = await enrolled("win-events-other", "192.0.2.65")
    assert send(client, other_token, with_events(event_log(1, 2))) == 204
    assert len(await stored_events(other)) == 2 and len(await stored_events(host)) == count + 4


@pytest.mark.asyncio
async def test_a_windows_event_raises_an_alert_through_an_event_rule(monkeypatch):
    import netcontrol.routes.state as state
    from netcontrol import syslog_rules

    syslog_rules.reset_state()
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setattr(state, "EVENT_RECEIVER_CONFIG", {"syslog_alerts": True})
    await db.create_syslog_alert_rule(
        syslog_rules.clean_custom_rule(
            {
                "name": "Service stopped unexpectedly",
                "match_type": "contains",
                "pattern": "WinEvent-System[7031]",
                "severity": "critical",
            }
        )
    )
    syslog_rules.invalidate_rules_cache()
    try:
        host, token = await enrolled("win-events-alert", "192.0.2.66")
        client = agent_client()
        # An event the rule does not name raises nothing.
        assert send(client, token, with_events(event_log(items=[windows_event(1, 7036)], last=1))) == 204
        assert await db.list_open_monitoring_alert_keys(host, alert_type="syslog") == []
        await silent_for(host, 30)
        assert send(client, token, with_events(event_log(2))) == 204
        (key,) = await db.list_open_monitoring_alert_keys(host, alert_type="syslog")
        assert key.startswith("syslog:custom_")
        # The same report again is no second event, so the alert is not counted again.
        (alert,) = [row for row in await db.get_monitoring_alerts(host_id=host) if row["dedup_key"] == key]
        await silent_for(host, 30)
        assert send(client, token, with_events(event_log(2))) == 204
        (again,) = [row for row in await db.get_monitoring_alerts(host_id=host) if row["dedup_key"] == key]
        assert (again["id"], again["occurrence_count"]) == (alert["id"], alert["occurrence_count"])
        assert alert["severity"] == "critical" and "Service stopped unexpectedly" in alert["message"]
        # The stored events of an agent are replayed after a restart of Plexus, with UDP actions off too.
        monkeypatch.setitem(state.EVENT_RECEIVER_CONFIG, "syslog_udp_actions", False)
        assert protocol.EVENT_TRANSPORT in syslog_rules._restore_transports()
    finally:
        syslog_rules.reset_state()
        syslog_rules.invalidate_rules_cache()
