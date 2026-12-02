"""Monitoring state on the topology status overlay
(``netcontrol.routes.topology_monitoring``, ``GET /api/topology/overlay/status``)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import interface_rules
from netcontrol.routes import monitoring, topology_monitoring as tm
from netcontrol.routes.monitoring import _track_availability_from_poll

from mcp_helpers import admin_client, user_client

OVERLAY = "/api/topology/overlay/status"

# ── Pure helpers ─────────────────────────────────────────────────────────────


def test_worst_severity_ranks_critical_over_warning_over_info():
    assert tm.worst_severity(None, "info") == "info"
    assert tm.worst_severity("info", "warning") == "warning"
    assert tm.worst_severity("critical", "warning") == "critical"
    assert tm.worst_severity("warning", None) == "warning"
    assert tm.worst_severity(None, None) is None


def test_interface_of_alert_reads_the_interface_from_the_dedup_key():
    assert tm.interface_of_alert(interface_rules.critical_down_key(7, "Te1/1/1")) == (7, "Te1/1/1")
    assert tm.interface_of_alert(interface_rules.interface_alert_key(7, "if_down", 3, "Gi1/0/1:sub")) == (
        7,
        "Gi1/0/1:sub",
    )
    # A rule's summary alert and a host alert name no interface.
    assert tm.interface_of_alert(interface_rules.summary_alert_key(7, "if_down", 3)) is None
    assert tm.interface_of_alert("7:cpu:threshold") is None
    assert tm.interface_of_alert("7:host_down:status") is None


def test_link_state_from_down_critical_and_alerting_ends():
    links = [
        {
            "id": 1,
            "source_host_id": 1,
            "source_interface": "GigabitEthernet0/2",
            "target_host_id": 2,
            "target_interface": "Gi0/1",
        },
        {"id": 2, "source_host_id": 2, "source_interface": "Gi0/3", "target_host_id": None, "target_interface": "eth0"},
        {"id": 3, "source_host_id": 3, "source_interface": "Gi0/4", "target_host_id": 2, "target_interface": "Gi0/9"},
    ]
    critical = interface_rules.build_critical_sets([(2, "Gi0/3")])
    alerts = [
        {
            "host_id": 2,
            "dedup_key": interface_rules.critical_down_key(2, "GigabitEthernet0/1"),
            "severity": "critical",
            "held": False,
        },
        {
            "host_id": 2,
            "dedup_key": interface_rules.interface_alert_key(2, "if_utilization_pct", 4, "Gi0/1"),
            "severity": "warning",
            "held": True,
        },
    ]
    result = {r["link_id"]: r for r in tm.build_link_monitoring(links, [(1, "Gi0/2")], critical, alerts)}
    assert set(result) == {1, 2}
    assert result[1]["down"] and result[1]["down_interfaces"] == ["GigabitEthernet0/2"]
    assert (result[1]["alerts_open"], result[1]["alerts_open_worst"]) == (1, "critical")
    assert (result[1]["alerts_acked"], result[1]["alerts_acked_worst"]) == (1, "warning")
    assert not result[1]["critical"]
    assert result[2]["critical"] and result[2]["critical_interfaces"] == ["Gi0/3"] and not result[2]["down"]


def test_suppression_covers_all_metrics_or_names_the_ones_it_covers():
    rows = [{"host_id": 5, "group_id": None, "metric": "cpu"}, {"host_id": None, "group_id": 9, "metric": ""}]
    assert tm.suppression_of(rows, 5, 1) == (False, ["cpu"])
    assert tm.suppression_of(rows, 6, 9) == (True, [])
    assert tm.suppression_of(rows, 6, 1) == (False, [])


def test_maintenance_window_covers_its_groups_or_every_host():
    windows = [{"name": "Core work", "group_ids": [4]}, {"name": "Everywhere", "group_ids": []}]
    assert tm.maintenance_of(windows, 4) == ["Core work", "Everywhere"]
    assert tm.maintenance_of(windows[:1], 5) == []


def test_active_windows_skips_inactive_and_unreadable_windows():
    now = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
    windows = [
        {"id": 1, "name": "now", "start_at": "2026-03-04T10:00:00Z", "end_at": "2026-03-04T14:00:00Z"},
        {"id": 2, "name": "later", "start_at": "2026-03-05T10:00:00Z", "end_at": "2026-03-05T14:00:00Z"},
        {"id": 3, "name": "off", "enabled": 0, "start_at": "2026-03-04T10:00:00Z", "end_at": "2026-03-04T14:00:00Z"},
        {"id": 4, "name": "bad", "start_at": "not a time", "end_at": ""},
    ]
    assert [w["id"] for w in tm.active_windows(windows, now)] == [1]


def test_entities_keep_down_and_degraded_devices():
    rows = [
        {
            "provider": "meraki",
            "org_ref": 1,
            "entity_type": "device",
            "entity_id": "d:A",
            "name": "edge-a",
            "state": "down",
            "alert_state": "down",
        },
        {
            "provider": "meraki",
            "org_ref": 1,
            "entity_type": "device",
            "entity_id": "d:B",
            "name": "edge-b",
            "state": "degraded",
            "alert_state": "",
        },
        {"provider": "meraki", "org_ref": 1, "entity_type": "uplink", "entity_id": "u:1", "state": "down"},
        {"provider": "cato", "org_ref": 2, "entity_type": "device", "entity_id": "s:1", "state": "up"},
    ]
    result = tm.build_entity_monitoring(rows, lambda row: row["entity_id"] == "d:B")
    assert [(e["entity_id"], e["state"], e["alerts_open"], e["muted"]) for e in result] == [
        ("d:A", "down", 1, False),
        ("d:B", "degraded", 0, True),
    ]


# ── The endpoint ─────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    monkeypatch.setitem(state.MONITORING_CONFIG, "critical_links_auto", False)
    monitoring.clear_critical_interface_cache()
    request.addfinalizer(monitoring.clear_critical_interface_cache)
    return admin_client(monkeypatch, request)


async def _poll(host_id: int, status: str, if_details: list[dict] | None = None) -> None:
    details = json.dumps(if_details or [])
    poll_id = await db.create_monitoring_poll(host_id, poll_status=status, if_details=details)
    await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)


async def _world() -> dict[str, int]:
    """core - dist - acc in group A (dist and acc stopped answering), other
    in group B linked to core. Alerts, a suppression and a maintenance
    window on group A, and a Meraki device that went down."""
    group_a = await db.create_group("map-a")
    group_b = await db.create_group("map-b")
    ids = {
        "a": group_a,
        "b": group_b,
        "core": await db.add_host(group_a, "core-01", "192.0.2.1", address_confirmed=True),
        "dist": await db.add_host(group_a, "dist-01", "192.0.2.2", address_confirmed=True),
        "acc": await db.add_host(group_a, "acc-01", "192.0.2.3", address_confirmed=True),
        "other": await db.add_host(group_b, "other-01", "192.0.2.4", address_confirmed=True),
    }
    ids["core_dist"] = await db.upsert_topology_link(
        ids["core"], "192.0.2.1", "GigabitEthernet0/2", ids["dist"], "192.0.2.2", "dist-01", "Gi0/1"
    )
    await db.upsert_topology_link(ids["dist"], "192.0.2.2", "Gi0/3", ids["acc"], "192.0.2.3", "acc-01", "Gi0/1")
    ids["other_core"] = await db.upsert_topology_link(
        ids["other"], "192.0.2.4", "Gi0/9", ids["core"], "192.0.2.1", "core-01", "Gi0/2"
    )
    for name in ("core", "dist", "acc", "other"):
        await _poll(ids[name], "ok")
    await _poll(
        ids["core"], "ok", [{"name": "GigabitEthernet0/2", "status": "down"}, {"name": "Gi0/5", "status": "admin_down"}]
    )
    for _ in range(2):
        await _poll(ids["dist"], "error")
        await _poll(ids["acc"], "error")
    await db.replace_critical_interfaces(ids["core"], ["Gi0/2"])

    core = ids["core"]
    await db.create_monitoring_alert(
        core, None, "threshold", "cpu", "CPU 95%", "warning", dedup_key=f"{core}:cpu:threshold"
    )
    await db.create_monitoring_alert(
        core,
        None,
        "status",
        interface_rules.CRITICAL_DOWN_METRIC,
        "Critical interface Gi0/2 is down",
        "critical",
        dedup_key=interface_rules.critical_down_key(core, "Gi0/2"),
    )
    held = await db.create_monitoring_alert(
        core,
        None,
        "threshold",
        "memory",
        "Memory 91%",
        "warning",
        dedup_key=f"{core}:memory:threshold",
        hold_acknowledged=True,
    )
    await db.acknowledge_monitoring_alert(held, "operator")
    # Acknowledged and not held: closed, not counted.
    closed = await db.create_monitoring_alert(core, None, "syslog", "syslog", "Link flap", "critical")
    await db.acknowledge_monitoring_alert(closed, "operator")
    await db.create_monitoring_alert(ids["other"], None, "threshold", "cpu", "CPU 92%", "info")

    future = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    await db.create_alert_suppression("core work", future, host_id=core)
    await db.create_alert_suppression("acc cpu", future, host_id=ids["acc"], metric="cpu")
    start = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    end = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    await db.create_maintenance_window("Site A upgrade", start, end, group_ids=[group_a])

    device = {"entity_type": "device", "entity_id": "d:Q2AA", "name": "branch-mx", "site": "Branch"}
    await db.apply_topology_entity_states("meraki", 1, [{**device, "state": "up"}])
    await db.apply_topology_entity_states("meraki", 1, [{**device, "state": "down"}])
    return ids


def _hosts(resp) -> dict[int, dict]:
    assert resp.status_code == 200, resp.text
    return {h["host_id"]: h for h in resp.json()["hosts"]}


def test_overlay_reports_monitoring_state_per_host_link_and_entity(admin):
    ids = admin.raw.portal.call(_world)
    resp = admin.get(OVERLAY)
    hosts = _hosts(resp)
    body = resp.json()

    core = hosts[ids["core"]]["monitoring"]
    assert core["reachability"] == "up"
    assert (core["alerts_open"], core["alerts_open_worst"]) == (2, "critical")
    assert (core["alerts_acked"], core["alerts_acked_worst"]) == (1, "warning")
    assert core["suppressed"] is True and core["suppressed_metrics"] == []
    assert core["maintenance"] == ["Site A upgrade"]
    # The existing findings fields are still there.
    assert hosts[ids["core"]]["drift_open"] == 0 and "audit_worst" in hosts[ids["core"]]

    dist = hosts[ids["dist"]]["monitoring"]
    assert dist["reachability"] == "down" and dist["down_since"]
    acc = hosts[ids["acc"]]["monitoring"]
    assert acc["reachability"] == "unreachable" and acc["unreachable_behind"] == ["dist-01"]
    assert acc["suppressed"] is False and acc["suppressed_metrics"] == ["cpu"]

    other = hosts[ids["other"]]["monitoring"]
    assert (other["reachability"], other["alerts_open"], other["maintenance"]) == ("up", 1, [])

    links = {link["link_id"]: link for link in body["links"]}
    assert set(links) == {ids["core_dist"], ids["other_core"]}
    core_dist = links[ids["core_dist"]]
    assert core_dist["down"] and core_dist["down_interfaces"] == ["GigabitEthernet0/2"]
    assert core_dist["critical"] and (core_dist["alerts_open"], core_dist["alerts_open_worst"]) == (1, "critical")
    # The other end of the same port, seen from the neighbor's link row.
    assert links[ids["other_core"]]["down"] and links[ids["other_core"]]["down_interfaces"] == ["Gi0/2"]

    assert body["entities"] == [
        {
            "provider": "meraki",
            "org_ref": 1,
            "entity_id": "d:Q2AA",
            "name": "branch-mx",
            "state": "down",
            "alerts_open": 1,
            "muted": False,
        }
    ]


def test_scoped_user_sees_only_their_hosts_and_links(admin):
    ids = admin.raw.portal.call(_world)
    viewer = user_client(admin, "map-b-viewer", features=["topology"], read_groups=[ids["b"]])
    resp = viewer.get(OVERLAY)
    hosts = _hosts(resp)
    assert set(hosts) == {ids["other"]}
    assert hosts[ids["other"]]["monitoring"]["alerts_open"] == 1
    # The link to core-01 (group A) is not visible, nor are the integrations.
    assert resp.json()["links"] == []
    assert resp.json()["entities"] == []


def test_overlay_without_monitoring_state_keeps_its_shape(admin):
    resp = admin.get(OVERLAY)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["hosts"] == [] and body["links"] == [] and body["entities"] == []
