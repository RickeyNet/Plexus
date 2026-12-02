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
    assert agent.firewall("rocky")["active_zones"] == ["public", "work"]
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
