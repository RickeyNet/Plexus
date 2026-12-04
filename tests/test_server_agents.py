"""Fleet agent parsers use sample outputs; enrollment and alerts use test PostgreSQL."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import routes.database as db
from netcontrol import server_agent_protocol as protocol, server_health_agent as agent
from netcontrol.mcp.auth import generate_token, hash_token
from netcontrol.routes import server_agents as endpoints
from routes.db import server_agents as store
from starlette.testclient import TestClient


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


def test_arch_feed_matches_only_native_affected_versions(monkeypatch, tmp_path):
    data = {
        "status": "Fixed",
        "packages": ["pam", "other"],
        "affected": "2",
        "fixed": "4",
        "issues": ["CVE-2025-12345"],
        "severity": "High",
    }

    def run(*args, **kwargs):
        if args[0] == "curl":
            assert args[-1] == agent.ARCH_FEED
            Path(args[-2]).write_text(json.dumps([data, {**data, "affected": "4"}]), encoding="utf-8")
        elif args[0] == "pacman":
            assert args[1] == "-Qn"
            return "pam 3\n"
        else:
            return str(int(args[1]) - int(args[2]))

    monkeypatch.setattr(agent.local, "run", run)
    assert agent.arch_cves(tmp_path)["findings"] == [
        {"id": "CVE-2025-12345", "package": "pam", "severity": "high", "installed": "3", "fixed": "4"},
    ]


@pytest.mark.parametrize(
    ("distro", "source"),
    [
        ("ubuntu", "canonical"),
        ("arch", "arch"),
        ("omarchy", "arch"),
        ("rhel", "dnf"),
        ("rocky", "dnf"),
        ("fedora", "dnf"),
    ],
)
def test_posture_dispatches_by_release(monkeypatch, tmp_path, distro, source):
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
    assert report["cves"]["reader"] == {"canonical": "ubuntu_cves", "arch": "arch_cves", "dnf": "dnf_cves"}[source]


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
    ("os_info", "cves"),
    [
        ({"ID": "debian", "VERSION_ID": "12", "VERSION_CODENAME": "bookworm"}, "debian_cves"),
        ({"ID": "debian", "VERSION_ID": "13", "VERSION_CODENAME": "trixie"}, "debian_cves"),
        ({"ID": "debian", "VERSION_CODENAME": "forky"}, None),
        ({"ID": "raspbian", "ID_LIKE": "debian", "VERSION_ID": "12", "VERSION_CODENAME": "bookworm"}, None),
    ],
)
def test_debian_family_posture(monkeypatch, tmp_path, os_info, cves):
    monkeypatch.setattr(agent.platform, "freedesktop_os_release", lambda: os_info)
    monkeypatch.setattr(agent.local, "check", lambda reader, *args: {"status": "ok", "reader": reader.__name__})
    report = agent.collect_posture({}, tmp_path)
    assert report["source"] == "debian"
    assert report["updates"]["reader"] == "updates"
    assert report["unattended"]["reader"] == "unattended"
    assert report["smart"]["reader"] == "smart_disks"
    assert report["cves"] == ({"status": "ok", "reader": cves} if cves else {"status": "unsupported"})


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


TRACKER = {
    "openssl": {
        "CVE-2025-1001": {
            "releases": {"bookworm": {"status": "resolved", "fixed_version": "3.0.17-1~deb12u2", "urgency": "high"}}
        },
        "CVE-2025-1002": {
            "releases": {"bookworm": {"status": "resolved", "fixed_version": "3.0.1-1", "urgency": "low"}}
        },
        "CVE-2025-1003": {"releases": {"bookworm": {"status": "open", "urgency": "unimportant"}}},
        "CVE-2025-1004": {"releases": {"bookworm": {"status": "undetermined", "urgency": "not yet assigned"}}},
        "CVE-2025-1005": {"releases": {"trixie": {"status": "open", "urgency": "high"}}},
        "TEMP-0000000-ABCDEF": {"releases": {"bookworm": {"status": "open", "urgency": "high"}}},
    },
    "not-installed": {"CVE-2025-2001": {"releases": {"bookworm": {"status": "open", "urgency": "high"}}}},
    "glibc": {
        "CVE-2025-3001": {"releases": {"bookworm": {"status": "open", "urgency": "not yet assigned"}}},
    },
}


def test_tracker_packages_streams_only_wanted_sources(tmp_path):
    path = tmp_path / "tracker.json"
    path.write_text(json.dumps(TRACKER, indent=1), encoding="utf-8")
    assert [name for name, _ in agent.tracker_packages(path, {"glibc", "openssl"})] == ["openssl", "glibc"]
    path.write_text(" { } ", encoding="utf-8")
    assert list(agent.tracker_packages(path, {"glibc"})) == []
    for broken in ("[]", '{"a": {} "b": {}}', '{"a": []}'):
        path.write_text(broken, encoding="utf-8")
        with pytest.raises(ValueError):
            list(agent.tracker_packages(path, {"a"}))


def test_debian_cves_compare_source_versions_with_dpkg(monkeypatch, tmp_path):
    def older(installed, fixed):  # enough of dpkg for the sample versions
        return installed.split("-")[0] < fixed.split("-")[0] or installed < fixed

    compared = []

    def run(*args, **kwargs):
        if args[0] == "dpkg-query":
            assert args[2] == "--showformat=${db:Status-Status}\t${source:Package}\t${source:Version}\n"
            return (
                "installed\topenssl\t3.0.16-1~deb12u1\n"
                "installed\topenssl\t3.0.16-1~deb12u1\n"
                "config-files\told\t1.0-1\n"
                "installed\tglibc\t2.36-9+deb12u10\n"
            )
        if args[0] == "curl":
            assert args[-1] == agent.DEBIAN_FEED
            Path(args[-2]).write_text(json.dumps(TRACKER), encoding="utf-8")
            return ""
        assert args[:2] == ("dpkg", "--compare-versions") and args[3] == "lt"
        compared.append(args[2:])
        if not older(args[2], args[4]):
            raise agent.subprocess.CalledProcessError(1, args)
        return ""

    monkeypatch.setattr(agent.local, "run", run)
    with pytest.raises(ValueError):
        agent.debian_cves("bullseye", tmp_path)
    result = agent.debian_cves("bookworm", tmp_path)
    assert result["findings"] == [
        {
            "id": "CVE-2025-1001",
            "severity": "high",
            "package": "openssl",
            "installed": "3.0.16-1~deb12u1",
            "fixed": "3.0.17-1~deb12u2",
        },
        {
            "id": "CVE-2025-1003",
            "severity": "negligible",
            "package": "openssl",
            "installed": "3.0.16-1~deb12u1",
            "fixed": None,
        },
        {
            "id": "CVE-2025-3001",
            "severity": "unknown",
            "package": "glibc",
            "installed": "2.36-9+deb12u10",
            "fixed": None,
        },
    ]
    assert result["total"] == 3
    assert result["incomplete"] == 1
    assert result["feed_fetched_at"]
    assert len(compared) == 2
    assert (tmp_path / "debian-security-tracker.json").exists()


def test_debian_version_comparison_rejects_option_like_versions(monkeypatch):
    monkeypatch.setattr(agent.local, "run", lambda *args, **kwargs: "")
    assert agent.debian_older("1:2.0-1", "1:2.0-2")
    with pytest.raises(ValueError):
        agent.debian_older("--help", "1.0")

    def fatal(*args, **kwargs):
        raise agent.subprocess.CalledProcessError(2, args)

    monkeypatch.setattr(agent.local, "run", fatal)
    with pytest.raises(agent.subprocess.CalledProcessError):
        agent.debian_older("1.0", "2.0")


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
        "smart": {"status": "ok", "total": 1, "disks": [{"name": "/dev/sda", "health": "passed"}]},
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
    message, value = endpoints.conditions({**row, "smart": failing, "health": health(storage=storage(zfs=pools))}, now)[
        "server_storage"
    ]
    assert message == "1 ZFS pool(s) not ONLINE; 1 disk(s) failing SMART health" and value == 2
    # Unknown reads: an old agent without storage, a failed zpool read, or a stale/absent SMART read.
    assert "server_storage" not in endpoints.conditions({**row, "health": health()}, now)
    assert "server_storage" not in endpoints.conditions(
        {**row, "health": health(storage=storage(zfs={"status": "error"}))}, now
    )
    assert "server_storage" not in endpoints.conditions({**row, "posture_at": now - timedelta(hours=3)}, now)
    assert "server_storage" not in endpoints.conditions({**row, "smart": None}, now)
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
    assert rows[0]["smart"]["disks"] == [{"name": "/dev/sda", "health": "passed"}]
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
