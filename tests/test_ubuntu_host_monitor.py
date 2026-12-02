"""Host report tests use sample Ubuntu/Docker outputs, without host privileges or network."""

import bz2
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import Response
from netcontrol import ubuntu_host_monitor as collector
from netcontrol.routes import host_monitor as api
from starlette.testclient import TestClient

CID = "a" * 64
IMAGE = "sha256:" + "b" * 64
OVAL = """<oval_results xmlns="http://oval.mitre.org/XMLSchema/oval-results-5">
  <oval_definitions xmlns="http://oval.mitre.org/XMLSchema/oval-definitions-5">
    <definitions>
      <definition id="a" class="vulnerability"><metadata>
        <reference source="CVE" ref_id="CVE-2025-12345"/><advisory><severity>High</severity></advisory>
      </metadata></definition>
      <definition id="b" class="vulnerability"><metadata>
        <reference source="CVE" ref_id="CVE-2025-54321"/>
      </metadata></definition>
      <definition id="c" class="vulnerability"><metadata>
        <reference source="CVE" ref_id="CVE-2025-11111"/>
      </metadata></definition>
    </definitions>
  </oval_definitions>
  <results><system><definitions>
    <definition definition_id="oval:com.ubuntu.noble:def:100" result="true"/>
    <definition definition_id="a" result="true"/>
    <definition definition_id="b" result="false"/>
    <definition definition_id="c" result="error"/>
  </definitions></system></results>
</oval_results>"""


def test_apt_only_reports_eligible_upgrades(monkeypatch, tmp_path):
    lists = tmp_path / "lists"
    lists.mkdir()
    assert collector.updates(lists, tmp_path) == {"status": "unavailable", "reboot_required": False}
    (lists / "archive_Packages.lz4").touch()
    periodic = tmp_path / "periodic"
    periodic.mkdir()
    (periodic / "update-success-stamp").touch()
    (tmp_path / "reboot-required").touch()

    def run(*args):
        assert args == ("apt-get", "-s", "--with-new-pkgs", "upgrade")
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
    monkeypatch.setattr(collector, "run", lambda *args: output)
    assert collector.unattended() == {"configured": expected}


def test_oval_feed_uses_oscap_and_reuses_cache(monkeypatch, tmp_path):
    commands = []

    def run(*args, **kwargs):
        commands.append(args[0])
        if args[0] == "curl":
            assert args[-1] == "https://security-metadata.canonical.com/oval/com.ubuntu.noble.cve.oval.xml.bz2"
            Path(args[-2]).write_bytes(bz2.compress(b"<sample/>"))
        else:
            assert args[:4] == ("oscap", "oval", "eval", "--without-syschar")
            assert Path(args[-1]).read_bytes() == b"<sample/>"
            Path(args[-2]).write_text(OVAL, encoding="utf-8")

    monkeypatch.setattr(collector.shutil, "which", lambda path: path)
    monkeypatch.setattr(collector, "run", run)
    for _ in range(2):
        report = collector.ubuntu_cves("noble", tmp_path)
        assert report.pop("feed_fetched_at")
        assert report == {
            "total": 1,
            "counts": {"high": 1},
            "incomplete": 1,
            "findings": [{"id": "CVE-2025-12345", "severity": "high"}],
        }
    assert commands == ["curl", "oscap", "oscap"]


def test_oval_wrong_release_is_not_clean(tmp_path):
    sample = tmp_path / "result.xml"
    sample.write_text(OVAL, encoding="utf-8")
    with pytest.raises(ValueError, match="did not evaluate"):
        collector.oval_results(sample, "jammy")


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

    def cves(*args):
        raise subprocess.TimeoutExpired("oscap", 300)

    scanned = []
    monkeypatch.setattr(collector, "ufw", ufw)
    monkeypatch.setattr(collector, "unattended", lambda: {"configured": False})
    monkeypatch.setattr(collector, "ubuntu_cves", cves)
    monkeypatch.setattr(collector, "image_cves", lambda image, _: scanned.append(image) or {"total": 0})
    checks = collector.collect(tmp_path, True)["checks"]
    assert checks["updates"]["status"] == "ok"
    assert checks["ufw"] == {"status": "unavailable"}
    assert checks["ubuntu_cves"] == {"status": "error"}
    assert checks["image_cves"]["images"][IMAGE] == {"status": "ok", "total": 0}
    assert scanned == [IMAGE]
    assert collector.collect(tmp_path, False)["checks"]["image_cves"] == {"status": "disabled"}
    monkeypatch.setattr(collector.platform, "freedesktop_os_release", lambda: {"ID": "debian"})
    assert collector.collect(tmp_path, True)["checks"] == {}


def test_api_report_states_and_allowlist(monkeypatch, tmp_path):
    response = Response()
    monkeypatch.delenv("APP_HOST_MONITOR_DIR", raising=False)
    assert api.host_monitor(response).status == "not_configured"
    monkeypatch.setenv("APP_HOST_MONITOR_DIR", str(tmp_path))
    assert api.host_monitor(response).status == "missing"
    path = tmp_path / "report.json"
    path.write_text("corrupt", encoding="utf-8")
    assert api.host_monitor(response).status == "invalid"
    report = {
        "schema_version": 1,
        "release": "24.04",
        "codename": "noble",
        "kernel": "6.8",
        "supported": True,
        "checks": {"ufw": {"status": "ok", "active": True, "incoming": "deny", "secret": "discard"}},
    }
    for age, status in [(timedelta(), "ok"), (timedelta(hours=3), "stale"), (timedelta(minutes=-15), "invalid")]:
        collector.publish(tmp_path, {**report, "collected_at": (datetime.now(UTC) - age).isoformat()})
        result = api.host_monitor(response)
        assert result.status == status
        assert "secret" not in result.model_dump_json()
    assert list(tmp_path.iterdir()) == [path]
    assert response.headers["Cache-Control"] == "no-store"
    monkeypatch.setattr(api, "_MAX_BYTES", 1)
    assert api.host_monitor(response).status == "invalid"


def test_report_symlink_is_rejected(monkeypatch, tmp_path):
    target = tmp_path / "target"
    target.touch()
    try:
        (tmp_path / "report.json").symlink_to(target)
    except OSError:
        pytest.skip("symlink creation unavailable")
    monkeypatch.setenv("APP_HOST_MONITOR_DIR", str(tmp_path))
    assert api.host_monitor(Response()).status == "invalid"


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
