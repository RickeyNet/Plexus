"""Host report tests use sample Ubuntu/Docker outputs, without host privileges or network."""

import json
import subprocess
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import Response
from netcontrol import ubuntu_host_monitor as collector
from netcontrol.routes import host_monitor as api
from starlette.testclient import TestClient

CID = "a" * 64
IMAGE = "sha256:" + "b" * 64


def test_apt_only_reports_eligible_upgrades(monkeypatch, tmp_path):
    lists = tmp_path / "lists"
    lists.mkdir()
    assert collector.updates(lists, tmp_path) == {"status": "unavailable", "reboot_required": False}
    (lists / "archive_Packages.lz4").touch()
    periodic = tmp_path / "periodic"
    periodic.mkdir()
    (periodic / "update-success-stamp").touch()
    (tmp_path / "reboot-required").touch()

    def run(*args, **kwargs):
        assert args == ("apt-get", "-s", "--with-new-pkgs", "upgrade")
        assert kwargs["unprivileged"] is True
        return "Inst openssl [3.0.1-1ubuntu1] (3.0.1-1ubuntu2 noble-security [amd64])\nInst dep (2 noble [amd64])"

    monkeypatch.setattr(collector, "run", run)
    result = collector.updates(lists, tmp_path)
    assert result.pop("indexes_refreshed_at")
    assert result == {
        "reboot_required": True,
        "total": 1,
        "packages": [{"name": "openssl", "installed": "3.0.1-1ubuntu1", "candidate": "3.0.1-1ubuntu2"}],
    }


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("Status: active\nDefault: deny (incoming), allow (outgoing)", {"active": True, "incoming": "deny"}),
        ("Status: inactive\n", {"active": False, "incoming": None}),
        ("", {"status": "error"}),
    ],
)
def test_ufw_status(monkeypatch, output, expected):
    monkeypatch.setattr(collector, "run", lambda *args: output)
    assert collector.check(collector.ufw) == {"status": "ok", **expected}


@pytest.mark.parametrize(("output", "expected"), [("upgrades='1'\n", True), ("upgrades='0'\n", False), ("", False)])
def test_unattended_configuration(monkeypatch, output, expected):
    monkeypatch.setattr(collector, "run", lambda *args, **kwargs: output)
    assert collector.unattended() == {"configured": expected}


def test_docker_projects_only_posture_fields(monkeypatch):
    def run(*args):
        assert args[:3] == ("docker", "--host", "unix:///var/run/docker.sock")
        if args[4] == "ls":
            return CID + "\n"
        assert args[4:6] == ("inspect", "--format")
        assert all(field not in args[6] for field in (".Env", ".Mounts", ".Labels", ".State.Health.Log"))
        assert args[7:] == (CID,)
        return json.dumps([CID, "/web", "web:latest", IMAGE, "running", "unhealthy", 2])

    monkeypatch.setattr(collector, "run", run)
    assert collector.containers() == {
        "total": 1,
        "containers": [
            {
                "id": CID,
                "name": "web",
                "image": "web:latest",
                "image_id": IMAGE,
                "state": "running",
                "health": "unhealthy",
                "restarts": 2,
            },
        ],
    }


def test_image_scan_local_id_allowlist_and_dedup(monkeypatch, tmp_path):
    finding = {
        "VulnerabilityID": "CVE-2025-12345",
        "Severity": "CRITICAL",
        "PkgName": "libssl",
        "InstalledVersion": "1",
        "FixedVersion": "2",
        "vendor_secret": "not returned",
    }

    def run(*args, **kwargs):
        assert args[:4] == ("trivy", "image", "--image-src", "docker")
        assert args[-1] == IMAGE
        return json.dumps(
            {
                "SchemaVersion": 2,
                "Results": [
                    {
                        "Class": "os-pkgs",
                        "Vulnerabilities": [finding, finding, {**finding, "VulnerabilityID": "GHSA-x"}],
                    },
                ],
            }
        )

    monkeypatch.setattr(collector, "run", run)
    assert collector.image_cves(IMAGE, tmp_path) == {
        "total": 1,
        "counts": {"critical": 1},
        "findings": [
            {"id": "CVE-2025-12345", "severity": "critical", "package": "libssl", "installed": "1", "fixed": "2"},
        ],
    }
    with pytest.raises(ValueError, match="image id"):
        collector.image_cves("--flag", tmp_path)


def test_collection_isolated_failures_and_distinct_images(monkeypatch, tmp_path):
    monkeypatch.setattr(
        collector.platform,
        "freedesktop_os_release",
        lambda: {
            "ID": "ubuntu",
            "VERSION_ID": "24.04",
            "VERSION_CODENAME": "noble",
        },
    )
    monkeypatch.setattr(collector.shutil, "which", lambda path: path)
    monkeypatch.setattr(collector, "containers", lambda: {"containers": [{"image_id": IMAGE}] * 2, "total": 2})
    monkeypatch.setattr(collector, "updates", lambda: {"total": 0})

    def ufw():
        raise FileNotFoundError

    def packages():
        raise subprocess.TimeoutExpired("dpkg-query", 60)

    scanned = []
    monkeypatch.setattr(collector, "ufw", ufw)
    monkeypatch.setattr(collector, "unattended", lambda: {"configured": False})
    monkeypatch.setattr(collector, "dpkg_packages", packages)
    monkeypatch.setattr(collector, "image_cves", lambda image, _: scanned.append(image) or {"total": 0})
    report = collector.collect(tmp_path, True)
    checks = report["checks"]
    assert checks["updates"]["status"] == "ok"
    assert checks["ufw"] == {"status": "unavailable"}
    assert "ubuntu_cves" not in checks  # Plexus assesses the inventory
    assert report["packages"] == {"status": "error"}
    assert report["distro"] == "ubuntu"
    assert checks["image_cves"]["images"][IMAGE] == {"status": "ok", "total": 0}
    assert scanned == [IMAGE]
    assert collector.collect(tmp_path, False)["checks"]["image_cves"] == {"status": "disabled"}
    monkeypatch.setattr(collector.platform, "freedesktop_os_release", lambda: {"ID": "debian"})
    report = collector.collect(tmp_path, True)
    assert report["checks"] == {}
    assert "packages" not in report


DPKG = (
    "installed\tlibssl3t64\t3.0.13-0ubuntu3.5\topenssl\t3.0.13-0ubuntu3.5\n"
    "installed\tzlib1g\t1:1.3.dfsg-3.1ubuntu2.1\tzlib\t1:1.3.dfsg-3.1ubuntu2.1\n"
    "installed\tzlib1g\t1:1.3.dfsg-3.1ubuntu2.1\tzlib\t1:1.3.dfsg-3.1ubuntu2.1\n"  # a second architecture
    "config-files\told-package\t1.0-1\told-package\t1.0-1\n"
    "not-installed\tgone\t\tgone\t\n"
)


def test_dpkg_inventory_reports_installed_packages_with_their_source(monkeypatch):
    calls = []

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return DPKG

    monkeypatch.setattr(collector, "run", run)
    assert collector.dpkg_packages() == {
        "manager": "dpkg",
        "total": 2,
        "rows": [
            ["libssl3t64", "3.0.13-0ubuntu3.5", "openssl", "3.0.13-0ubuntu3.5"],
            ["zlib1g", "1:1.3.dfsg-3.1ubuntu2.1", "zlib", "1:1.3.dfsg-3.1ubuntu2.1"],
        ],
    }
    (args, kwargs), *_ = calls
    assert args[:2] == ("dpkg-query", "--show")
    assert "${source:Package}" in args[2] and "${source:Version}" in args[2]
    assert kwargs["unprivileged"] is True
    # The cap keeps the real count; option-like or odd values are refused, not passed on.
    monkeypatch.setattr(collector.protocol, "MAX_PACKAGES", 1)
    assert collector.dpkg_packages()["rows"] == [["libssl3t64", "3.0.13-0ubuntu3.5", "openssl", "3.0.13-0ubuntu3.5"]]
    assert collector.dpkg_packages()["total"] == 2
    for broken in ("installed\t--help\t1.0\tx\t1.0\n", "installed\tx\t1.0 beta\tx\t1.0\n", "installed\tx\t1.0\n"):
        monkeypatch.setattr(collector, "run", lambda *args, broken=broken, **kwargs: broken)
        assert collector.check(collector.dpkg_packages) == {"status": "error"}


def test_pacman_inventory_reports_native_packages(monkeypatch):
    monkeypatch.setattr(collector, "run", lambda *args, **kwargs: "pam 1.7.0-1\nopenssl 3.4.1-1\nlinux 6.13.arch1-1\n")
    assert collector.pacman_packages() == {
        "manager": "pacman",
        "total": 3,
        "rows": [["linux", "6.13.arch1-1"], ["openssl", "3.4.1-1"], ["pam", "1.7.0-1"]],
    }
    monkeypatch.setattr(collector, "run", lambda *args, **kwargs: "pam\n")
    assert collector.check(collector.pacman_packages) == {"status": "error"}


def test_readers_drop_root_for_unprivileged_commands(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, stdout="out")

    account = types.SimpleNamespace(pw_uid=65534, pw_gid=65534)
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace(getpwnam=lambda name: account))
    monkeypatch.setattr(collector.sys, "platform", "linux")
    monkeypatch.setattr(collector.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(collector.subprocess, "run", fake_run)
    assert collector.run("dpkg-query", "--show", unprivileged=True) == "out"
    assert (seen["user"], seen["group"], seen["extra_groups"], seen["env"]["HOME"]) == (65534, 65534, [], "/")
    seen.clear()
    collector.run("ufw", "status")
    assert "user" not in seen
    monkeypatch.setattr(collector.os, "geteuid", lambda: 1000, raising=False)
    collector.run("dpkg-query", "--show", unprivileged=True)
    assert "user" not in seen  # already unprivileged: nothing to drop


def report_file(tmp_path, age=timedelta(), **extra):
    report = {
        "schema_version": 1,
        "release": "24.04",
        "codename": "noble",
        "kernel": "6.8",
        "supported": True,
        "checks": {"ufw": {"status": "ok", "active": True, "incoming": "deny", "secret": "discard"}},
        "collected_at": (datetime.now(UTC) - age).isoformat(),
        **extra,
    }
    collector.publish(tmp_path, report)
    return report


async def test_api_report_states_and_allowlist(monkeypatch, tmp_path):
    response = Response()
    monkeypatch.delenv("APP_HOST_MONITOR_DIR", raising=False)
    assert (await api.host_monitor(response)).status == "not_configured"
    monkeypatch.setenv("APP_HOST_MONITOR_DIR", str(tmp_path))
    assert (await api.host_monitor(response)).status == "missing"
    path = tmp_path / "report.json"
    path.write_text("corrupt", encoding="utf-8")
    assert (await api.host_monitor(response)).status == "invalid"
    for age, status in [(timedelta(), "ok"), (timedelta(hours=3), "stale"), (timedelta(minutes=-15), "invalid")]:
        report_file(tmp_path, age)
        result = await api.host_monitor(response)
        assert result.status == status
        assert "secret" not in result.model_dump_json()
    assert list(tmp_path.iterdir()) == [path]
    assert response.headers["Cache-Control"] == "no-store"
    monkeypatch.setattr(api, "_MAX_BYTES", 1)
    assert (await api.host_monitor(response)).status == "invalid"


INVENTORY = {
    "status": "ok",
    "manager": "dpkg",
    "total": 2,
    "rows": [
        ["libssl3t64", "3.0.13-0ubuntu3.5", "openssl", "3.0.13-0ubuntu3.5"],
        ["zlib1g", "1:1.3.dfsg-3.1ubuntu2.1", "zlib", "1:1.3.dfsg-3.1ubuntu2.1"],
    ],
}
ASSESSED = {
    "status": "ok",
    "total": 1,
    "counts": {"critical": 1},
    "findings": [{"id": "CVE-2025-12345", "severity": "critical", "package": "openssl"}],
    "feed_fetched_at": "2026-01-01T00:00:00+00:00",
    "incomplete": 0,
}


async def test_api_assesses_the_inventory_and_never_returns_its_rows(monkeypatch, tmp_path):
    asked = []

    async def want(*args):
        asked.append(("want", *args))

    async def assess(**kwargs):
        asked.append(("assess", kwargs["distro"], kwargs["codename"], kwargs["packages"]["total"]))
        return ASSESSED

    monkeypatch.setattr(api.os_cves, "want", want)
    monkeypatch.setattr(api.os_cves, "assess", assess)
    api._assessed.clear()
    monkeypatch.setenv("APP_HOST_MONITOR_DIR", str(tmp_path))
    report_file(tmp_path, distro="ubuntu", packages=INVENTORY)
    for _ in range(2):  # the second read of the same report is answered from the cache
        result = (await api.host_monitor(Response())).model_dump(mode="json", exclude_none=True)
    assert result["report"]["checks"]["ubuntu_cves"]["counts"] == {"critical": 1}
    assert result["report"]["packages"] == {"status": "ok", "manager": "dpkg", "total": 2}
    assert "libssl3t64" not in json.dumps(result)
    assert asked == [
        ("want", "ubuntu", "24.04", "noble"),
        ("assess", "ubuntu", "noble", 2),
        ("want", "ubuntu", "24.04", "noble"),
    ]

    async def broken(**kwargs):
        raise RuntimeError("feed")

    monkeypatch.setattr(api.os_cves, "assess", broken)
    api._assessed.clear()
    result = await api.host_monitor(Response())
    assert result.report.checks.ubuntu_cves.status == "error"
    # A collector of an earlier release sent its own check: shown as before.
    report_file(tmp_path, checks={"ubuntu_cves": {"status": "ok", "total": 0, "counts": {}}})
    result = await api.host_monitor(Response())
    assert result.report.checks.ubuntu_cves.total == 0 and result.report.packages is None
    # An inventory the collector could not read is an error, not a clean result.
    report_file(tmp_path, packages={"status": "error"})
    assert (await api.host_monitor(Response())).report.checks.ubuntu_cves.status == "error"


@pytest.mark.parametrize(
    "packages",
    [
        {**INVENTORY, "rows": [["libssl3t64", "3.0.13"]]},  # dpkg rows have four values
        {**INVENTORY, "manager": "pacman"},
        {**INVENTORY, "rows": [["--option", "1", "x", "1"]]},
        {**INVENTORY, "rows": [["a" * 129, "1", "x", "1"]]},
        {**INVENTORY, "total": 1},  # fewer installed than listed
        {**INVENTORY, "manager": None},
        {**INVENTORY, "extra": 1},
        {**INVENTORY, "rows": [["pam", "1"]] * 10_001, "manager": "pacman", "total": 10_001},
    ],
)
def test_inventory_is_strictly_validated(packages):
    with pytest.raises(ValueError):
        api.PackagesCheck.model_validate_json(json.dumps(packages))


async def test_report_symlink_is_rejected(monkeypatch, tmp_path):
    target = tmp_path / "target"
    target.touch()
    try:
        (tmp_path / "report.json").symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")
    monkeypatch.setenv("APP_HOST_MONITOR_DIR", str(tmp_path))
    assert (await api.host_monitor(Response())).status == "invalid"


def test_route_uses_admin_gate(monkeypatch):
    import netcontrol.app as app_module

    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    client = TestClient(app_module.app)
    endpoint = "/api/admin/host-monitor"
    assert client.get(endpoint).status_code in (401, 403)

    async def authenticated(*args):
        return {"user_id": 7}

    role = "viewer"

    async def user(*args):
        return {"role": role}

    monkeypatch.setattr(app_module, "require_auth", authenticated)
    monkeypatch.setattr(app_module, "_load_request_user", user)
    monkeypatch.delenv("APP_HOST_MONITOR_DIR", raising=False)
    assert client.get(endpoint).status_code == 403
    role = "admin"
    response = client.get(endpoint)
    assert response.status_code == 200
    assert response.json() == {"status": "not_configured"}
    assert client.post(endpoint).status_code in (401, 403, 405)
