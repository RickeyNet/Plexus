"""Tests for the Dashboard checks row (``GET /api/dashboard/checks``,
``netcontrol.dashboard_checks``).

Covers, with no network access:
  * counts per section for an admin (services, synthetic probes, path
    tests by state, SLA compliance by host, devices with open advisories),
    disabled checks counted apart from the states
  * a section is left out without the feature that gates its page, and the
    endpoint itself needs the dashboard feature
  * a caller limited to one inventory group counts only what each section's
    own list shows them
  * an install with nothing created: every section present, all zero

Every name and address here is invented (documentation ranges only).
"""

from __future__ import annotations

import asyncio

import netcontrol.app as app_module
import pytest
import routes.database as db
from netcontrol.routes import state

from mcp_helpers import CsrfClient, admin_client, user_client

URL = "/api/dashboard/checks"
SECTIONS = {"services", "probes", "path_tests", "sla", "software"}
MONITORING_SECTIONS = {"services", "probes", "path_tests", "sla"}


async def _never(_loop_fn) -> None:
    """Stands in for ``_start_jittered``: the background loops (probe and
    path test schedulers, service and SLA evaluation, software refresh)
    never start, so the seeded states stay as written."""
    return None


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    monkeypatch.setattr(app_module, "_start_jittered", _never)
    return admin_client(monkeypatch, request)


async def _insert(conn, sql: str, params: tuple) -> int:
    cursor = await conn.execute(sql + " RETURNING id", params)
    return int((await cursor.fetchone())["id"])


async def _seed() -> dict[str, int]:
    """Groups east and west, one host each, and checks of both:

    probes      east: up, down, disabled (up); west: down; no host: up
    path tests  east: reached, error; west: unreached; no host: unknown
    services    east host: up; east + west hosts: down; east probe: degraded;
                west host, disabled: down
    SLA         east host: met and breach (worst: breach); west host: met
    software    east device: critical + medium open; west device: medium
                open, critical resolved; organization device: high open;
                a second west device with nothing open
    """
    w: dict[str, int] = {}
    w["east"] = await db.create_group("east")
    w["west"] = await db.create_group("west")
    w["he"] = await db.add_host(w["east"], "edge-east", "192.0.2.10")
    w["hw"] = await db.add_host(w["west"], "edge-west", "198.51.100.10")
    conn = await db.get_db()
    try:
        probe = "INSERT INTO synthetic_probes (name, probe_type, target, host_id, enabled, status) VALUES (?, 'icmp', ?, ?, ?, ?)"
        w["p_east_up"] = await _insert(conn, probe, ("east up", "192.0.2.20", w["he"], 1, "up"))
        await _insert(conn, probe, ("east down", "192.0.2.21", w["he"], 1, "down"))
        await _insert(conn, probe, ("east off", "192.0.2.22", w["he"], 0, "up"))
        await _insert(conn, probe, ("west down", "198.51.100.20", w["hw"], 1, "down"))
        await _insert(conn, probe, ("hostless up", "203.0.113.20", None, 1, "up"))

        path = "INSERT INTO path_tests (name, target, host_id, enabled, status) VALUES (?, ?, ?, 1, ?)"
        await _insert(conn, path, ("east reached", "192.0.2.30", w["he"], "reached"))
        await _insert(conn, path, ("east error", "192.0.2.31", w["he"], "error"))
        await _insert(conn, path, ("west unreached", "198.51.100.30", w["hw"], "unreached"))
        await _insert(conn, path, ("hostless", "203.0.113.30", None, "unknown"))

        service = "INSERT INTO services (name, enabled, status) VALUES (?, ?, ?)"
        member = "INSERT INTO service_members (service_id, member_type, host_id, probe_id) VALUES (?, ?, ?, ?)"
        for name, enabled, status, members in (
            ("east web", 1, "up", [("host", w["he"], None)]),
            ("stretched", 1, "down", [("host", w["he"], None), ("host", w["hw"], None)]),
            ("east portal", 1, "degraded", [("probe", None, w["p_east_up"])]),
            ("west retired", 0, "down", [("host", w["hw"], None)]),
        ):
            service_id = await _insert(conn, service, (name, enabled, status))
            for kind, host_id, probe_id in members:
                await conn.execute(member, (service_id, kind, host_id, probe_id))

        target = "INSERT INTO sla_targets (name, metric, target_value, warning_value) VALUES (?, 'uptime', 99.9, 99.0)"
        t1 = await _insert(conn, target, ("uptime",))
        t2 = await _insert(conn, target, ("strict uptime",))
        status = (
            "INSERT INTO sla_target_status (target_id, host_id, metric, status, evaluated_at) "
            "VALUES (?, ?, 'uptime', ?, '2026-01-02 00:00:00')"
        )
        for target_id, host_id, sla_status in ((t1, w["he"], "met"), (t2, w["he"], "breach"), (t1, w["hw"], "met")):
            await conn.execute(status, (target_id, host_id, sla_status))

        version = "INSERT INTO software_versions (device_key, source, host_id, name, platform, version) VALUES (?, ?, ?, ?, 'ios-xe', '17.9.4')"
        await conn.execute(version, ("inventory:east", "inventory", w["he"], "edge-east"))
        await conn.execute(version, ("inventory:west", "inventory", w["hw"], "edge-west"))
        await conn.execute(version, ("inventory:west-2", "inventory", w["hw"], "edge-west-2"))
        await conn.execute(version, ("meraki:1:Q2XX-0000-0001", "meraki", None, "branch-ap"))
        alert = "INSERT INTO software_alerts (device_key, advisory_id, severity, resolved_at) VALUES (?, ?, ?, ?)"
        for device_key, advisory, severity, resolved in (
            ("inventory:east", "ADV-1", "critical", ""),
            ("inventory:east", "ADV-2", "medium", ""),
            ("inventory:west", "ADV-2", "medium", ""),
            ("inventory:west", "ADV-1", "critical", "2026-01-03 00:00:00"),
            ("meraki:1:Q2XX-0000-0001", "ADV-3", "high", ""),
        ):
            await conn.execute(alert, (device_key, advisory, severity, resolved))
        await conn.commit()
    finally:
        await conn.close()
    return w


def _seeded() -> dict[str, int]:
    return asyncio.run(_seed())


def test_admin_counts_every_section(admin):
    _seeded()
    resp = admin.get(URL)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == SECTIONS
    assert body["services"] == {"total": 4, "disabled": 1, "up": 1, "degraded": 1, "down": 1, "unknown": 0}
    assert body["probes"] == {"total": 5, "disabled": 1, "up": 2, "down": 2, "unknown": 0}
    assert body["path_tests"] == {
        "total": 4,
        "disabled": 0,
        "reached": 1,
        "unreached": 1,
        "error": 1,
        "unknown": 1,
    }
    assert body["sla"] == {
        "met": 1,
        "warn": 0,
        "breach": 1,
        "no_data": 0,
        "hosts": 2,
        "evaluated_at": "2026-01-02 00:00:00",
    }
    assert body["software"] == {"tracked": 4, "with_open": 3, "with_critical": 2}


def test_sections_follow_the_callers_features(admin):
    _seeded()
    viewer = user_client(admin, "checks-viewer", features=["dashboard"])
    assert viewer.get(URL).json() == {}
    monitor = user_client(admin, "checks-monitor", features=["dashboard", "monitoring"])
    assert set(monitor.get(URL).json()) == MONITORING_SECTIONS
    patcher = user_client(admin, "checks-software", features=["dashboard", "software"])
    assert set(patcher.get(URL).json()) == {"software"}
    # The endpoint itself is a Dashboard read.
    no_dashboard = user_client(admin, "checks-no-dashboard", features=["monitoring", "software"])
    assert no_dashboard.get(URL).status_code == 403


def test_scoped_caller_counts_only_its_groups(admin):
    w = _seeded()
    east = user_client(admin, "east-reader", features=["dashboard", "monitoring", "software"], read_groups=[w["east"]])
    resp = east.get(URL)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Services whose every member is an east host or an east host's probe.
    assert body["services"] == {"total": 2, "disabled": 0, "up": 1, "degraded": 1, "down": 0, "unknown": 0}
    # Probes and path tests of east hosts (none of west, none without a host).
    assert body["probes"] == {"total": 3, "disabled": 1, "up": 1, "down": 1, "unknown": 0}
    assert body["path_tests"] == {
        "total": 2,
        "disabled": 0,
        "reached": 1,
        "unreached": 0,
        "error": 1,
        "unknown": 0,
    }
    assert body["sla"]["hosts"] == 1 and body["sla"]["breach"] == 1 and body["sla"]["met"] == 0
    assert body["software"] == {"tracked": 1, "with_open": 1, "with_critical": 1}
    # The section counts match the lists the same caller gets.
    assert len(east.get("/api/monitoring/services").json()["services"]) == body["services"]["total"]
    assert len(east.get("/api/monitoring/probes").json()["probes"]) == body["probes"]["total"]
    assert len(east.get("/api/monitoring/path-tests").json()["path_tests"]) == body["path_tests"]["total"]


def test_nothing_created_gives_zero_counts(admin):
    body = admin.get(URL).json()
    assert set(body) == SECTIONS
    assert body["services"] == {"total": 0, "disabled": 0, "up": 0, "degraded": 0, "down": 0, "unknown": 0}
    assert body["probes"] == {"total": 0, "disabled": 0, "up": 0, "down": 0, "unknown": 0}
    assert body["path_tests"]["total"] == 0
    assert body["sla"] == {"met": 0, "warn": 0, "breach": 0, "no_data": 0, "hosts": 0, "evaluated_at": None}
    assert body["software"] == {"tracked": 0, "with_open": 0, "with_critical": 0}
