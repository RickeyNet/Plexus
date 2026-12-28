"""Flapping alerts (``netcontrol.flapping``): polled hosts and collected devices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import netcontrol.incidents as incidents
import netcontrol.routes.meraki_alerts as meraki_feed
import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol import flapping
from netcontrol.integrations.meraki import alerts as meraki_alerts, alerts_sample as sample
from netcontrol.routes.monitoring import _track_availability_from_poll
from routes.db import monitoring as db_monitoring

ORG = 71


def test_assess_counts_the_window_and_after_a_close():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    times = [now - timedelta(minutes=m) for m in (40, 20, 15, 10, 5)]
    verdict = flapping.assess(times, now, 4, 30)
    assert (verdict.count, verdict.starts, verdict.quiet) == (4, True, False)
    assert not flapping.assess(times, now, 0, 30).starts
    assert flapping.assess(times, now, 4, 30, closed_at=now - timedelta(minutes=12)).count == 2
    assert flapping.assess(times, now + timedelta(minutes=30), 4, 30, opened_at=now).quiet


def test_settings_are_kept_in_range():
    assert state._sanitize_monitoring_config({})["flap_change_count"] == 4
    assert state._sanitize_monitoring_config({})["flap_window_minutes"] == 30
    kept = state._sanitize_monitoring_config({"flap_change_count": 1, "flap_window_minutes": 1})
    assert (kept["flap_change_count"], kept["flap_window_minutes"]) == (2, 5)
    assert state._sanitize_monitoring_config({"flap_change_count": 0})["flap_change_count"] == 0


@pytest.fixture
def notices(monkeypatch):
    """Every raise and recovery notice, as ``(event, metric)``."""
    sent: list[tuple[str, str]] = []

    async def created(event: dict) -> None:
        sent.append(("raised", event["metric"]))

    async def resolved(event: dict) -> None:
        sent.append(("resolved", event["metric"]))

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", created)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", resolved)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    for key, value in (("host_down_after_polls", 1), ("default_cooldown_minutes", 0), ("flap_change_count", 4), ("flap_window_minutes", 30)):
        monkeypatch.setitem(state.MONITORING_CONFIG, key, value)
    return sent


async def _open() -> list[str]:
    return sorted(r["metric"] for r in await db_module.get_monitoring_alerts(acknowledged=False))


async def _age_history(minutes: int = 31) -> None:
    """Move every state change and alert back, as if ``minutes`` had passed."""
    db = await db_module.get_db()
    try:
        for table, column in (
            ("availability_transitions", "transition_at"),
            ("topology_availability_transitions", "transition_at"),
            ("monitoring_alerts", "created_at"),
        ):
            await db.execute(f"UPDATE {table} SET {column} = datetime('now', '-{int(minutes)} minutes')")
        await db.commit()
    finally:
        await db.close()


# ── Polled hosts ─────────────────────────────────────────────────────────────


async def _host() -> int:
    await db_module.init_db()
    group_id = await db_module.create_group("flapping-test")
    return await db_module.add_host(group_id, "edge-01", "192.0.2.10", address_confirmed=True)


async def _poll(host_id: int, *statuses: str, suppressions: list | None = None) -> None:
    for status in statuses:
        poll_id = await db_module.create_monitoring_poll(host_id, poll_status=status)
        await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)
        await monitoring._evaluate_host_reachability(suppressions or [])


async def test_host_flapping_starts_and_holds_the_notices(notices):
    host = await _host()
    await _poll(host, "ok", "error", "ok", "error")
    assert notices == [("raised", "host_down"), ("resolved", "host_down"), ("raised", "host_down")]
    notices.clear()

    await _poll(host, "ok")
    assert await _open() == ["host_flapping"]
    await _poll(host, "error", "ok", "error")
    assert notices == [("raised", "host_flapping")]
    (alert,) = await db_module.get_monitoring_alerts(acknowledged=False)
    assert "7 changes" in alert["message"]


async def test_host_flapping_ends_up_with_one_recovery(notices):
    host = await _host()
    await _poll(host, "ok", "error", "ok", "error", "ok")
    notices.clear()
    await _age_history()
    await monitoring._evaluate_host_reachability([])
    assert await _open() == []
    assert notices == [("resolved", "host_flapping")]


async def test_host_flapping_ends_down_with_the_down_alert(notices):
    host = await _host()
    await _poll(host, "ok", "error", "ok", "error", "ok", "error")
    notices.clear()
    await _age_history()
    await monitoring._evaluate_host_reachability([])
    assert await _open() == ["host_down"]
    assert notices == [("raised", "host_down")]


async def test_suppressed_host_raises_no_flapping_alert(notices):
    host = await _host()
    suppression = [{"host_id": host, "group_id": None, "metric": "host_down"}]
    await _poll(host, "ok", "error", "ok", "error", "ok", suppressions=suppression)
    assert await _open() == []
    assert notices == []


async def test_missed_polls_too_short_to_report_are_not_flapping(notices, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    host = await _host()
    await _poll(host, "ok", "error", "ok", "error", "ok")
    assert await _open() == []
    assert notices == []


async def test_a_single_missed_poll_does_not_end_flapping(notices, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    host = await _host()
    await _poll(host, "ok", "error", "error", "ok", "error", "error", "ok")
    assert await _open() == ["host_flapping"]
    notices.clear()
    await _age_history()
    await _poll(host, "error")
    assert await _open() == ["host_flapping"]
    await _poll(host, "ok")
    assert await _open() == []
    assert notices == [("resolved", "host_flapping")]


# ── Interfaces of polled hosts ───────────────────────────────────────────────


async def _poll_port(host_id: int, *statuses: str, suppressions: list | None = None) -> None:
    for status in statuses:
        res = monitoring.failed_poll_result(host_id, "")
        res.update(
            poll_status="ok",
            if_down_count=int(status == "down"),
            if_details=[{"if_index": 1, "name": "Gi0/1", "status": status}],
        )
        poll_id = await db_module.create_monitoring_poll(host_id, poll_status="ok")
        await _track_availability_from_poll(res, poll_id)
        await monitoring._evaluate_alerts_for_poll(res, poll_id, None, [], suppressions=suppressions or [])


@pytest.mark.parametrize(
    ("last", "left", "sent"),
    [
        ("up", [], [("resolved", flapping.INTERFACE_METRIC)]),
        ("down", ["interface_down"], [("raised", "interface_down")]),
    ],
)
async def test_interface_flapping(notices, monkeypatch, last, left, sent):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "all")
    host = await _host()
    await _poll_port(host, "up", "down", "up", "down", "up")
    assert await _open() == [flapping.INTERFACE_METRIC]
    notices.clear()
    await _poll_port(host, "down", "up", last)
    assert notices == []
    (alert,) = await db_module.get_monitoring_alerts(acknowledged=False)
    assert "Gi0/1" in alert["message"] and "changes" in alert["message"]

    await _age_history()
    await _poll_port(host, last)
    assert await _open() == left
    assert notices == sent


async def test_interface_flapping_turned_off(notices, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "flap_change_count", 0)
    host = await _host()
    await _poll_port(host, "up", "down", "up", "down", "up")
    assert flapping.INTERFACE_METRIC not in await _open()


async def test_non_critical_port_outside_the_down_scope_raises_no_flapping_alert(notices, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "critical")
    host = await _host()
    await _poll_port(host, "up", "down", "up", "down", "up")
    assert await _open() == []
    assert notices == []


async def test_port_with_down_alerts_suppressed_raises_no_flapping_alert(notices, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "all")
    host = await _host()
    suppression = [{"host_id": host, "group_id": None, "metric": "interface_down"}]
    await _poll_port(host, "up", "down", "up", "down", "up", suppressions=suppression)
    assert await _open() == []
    assert notices == []


async def test_port_of_a_flapping_host_raises_no_flapping_alert(notices, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "all")
    host = await _host()
    await _poll(host, "ok", "error", "ok", "error", "ok")
    assert await _open() == [flapping.HOST_METRIC]
    notices.clear()
    await _poll_port(host, "up", "down", "up", "down", "up")
    assert await _open() == [flapping.HOST_METRIC]
    assert ("raised", flapping.INTERFACE_METRIC) not in notices


# ── Collected devices ────────────────────────────────────────────────────────


def _snapshot(status: str, host_id: int) -> dict:
    node = {"id": "gw1", "kind": "appliance", "label": "Gateway 1", "status": status, "site": "s1"}
    node["inventory"] = {"host_id": host_id}
    return {
        "sites": [{"id": "s1", "name": "Site 1", "status": "online"}],
        "nodes": [node],
        "edges": [],
        "collection": {"errors": []},
    }


async def _collect(host_id: int, *statuses: str) -> None:
    for status in statuses:
        await tracking.record_snapshot_states("appgate", ORG, _snapshot(status, host_id))


_DOWN = "topology device"


async def test_collected_device_flapping_holds_the_notices(notices):
    host = await _host()
    await _collect(host, "online", "offline", "online", "offline")
    notices.clear()
    await _collect(host, "online", "offline", "online", "offline")
    assert await _open() == [flapping.ENTITY_METRIC]
    assert notices == [("raised", flapping.ENTITY_METRIC)]


@pytest.mark.parametrize(
    ("last", "left", "sent"),
    [
        ("online", [], [("resolved", flapping.ENTITY_METRIC)]),
        ("offline", [_DOWN], [("raised", _DOWN)]),
    ],
)
async def test_collected_device_flapping_ends(notices, last, left, sent):
    host = await _host()
    await _collect(host, "online", "offline", "online", "offline", "online")
    if last == "offline":
        await _collect(host, "offline")
    notices.clear()
    await _age_history()
    await tracking.evaluate_flapping()
    assert await _open() == left
    assert notices == sent


@pytest.mark.parametrize(
    ("last", "left", "sent"),
    [
        (["offline"], [_DOWN], [("raised", _DOWN)]),
        ([], [], []),
    ],
)
async def test_collected_device_flapping_resolved_by_a_person(notices, last, left, sent):
    host = await _host()
    await _collect(host, "online", "offline", "online", "offline", "online", *last)
    [alert] = await db_module.get_monitoring_alerts(acknowledged=False)
    assert alert["metric"] == flapping.ENTITY_METRIC
    notices.clear()
    assert await db_module.resolve_alerts_by_operator([alert["id"]], "admin") == 1
    for _ in range(2):  # the second check adds nothing
        await tracking.evaluate_flapping()
    assert await _open() == left
    assert notices == sent


async def test_collected_device_left_degraded_after_a_resolve_alerts_once(notices):
    host = await _host()
    await _collect(host, "online", "offline", "online", "offline", "online", "alerting")
    [alert] = await db_module.get_monitoring_alerts(acknowledged=False)
    assert alert["metric"] == flapping.ENTITY_METRIC
    notices.clear()
    assert await db_module.resolve_alerts_by_operator([alert["id"]], "admin") == 1
    for _ in range(2):  # the second check adds nothing
        await tracking.evaluate_flapping()
    [degraded] = await db_module.get_monitoring_alerts(acknowledged=False)
    assert (degraded["metric"], degraded["severity"]) == (_DOWN, "warning")
    assert "is degraded" in degraded["message"]
    assert notices == [("raised", _DOWN)]


async def test_muted_device_left_down_after_a_resolve_raises_nothing(notices):
    host = await _host()
    await _collect(host, "online", "offline", "online", "offline", "online", "offline")
    [alert] = await db_module.get_monitoring_alerts(acknowledged=False)
    assert alert["metric"] == flapping.ENTITY_METRIC
    mute = await db_module.create_topology_mute(
        "appgate", ORG, "entity", entity_type="device", entity_id="gw1", reason="lab", created_by="admin"
    )
    notices.clear()
    assert await db_module.resolve_alerts_by_operator([alert["id"]], "admin") == 1
    for _ in range(2):
        await tracking.evaluate_flapping()
    assert await _open() == []
    assert notices == []
    # Unmuting raises nothing retroactively, also with the device still down.
    assert await db_module.delete_topology_mute(mute["id"])
    await tracking.evaluate_flapping()
    await _collect(host, "offline")
    assert await _open() == []
    assert notices == []


async def test_acknowledged_flapping_alert_brings_no_down_alert(notices):
    host = await _host()
    await _collect(host, "online", "offline", "online", "offline", "online", "offline")
    [alert] = await db_module.get_monitoring_alerts(acknowledged=False)
    assert alert["metric"] == flapping.ENTITY_METRIC
    notices.clear()
    assert await db_module.acknowledge_monitoring_alert(alert["id"], "admin")
    for _ in range(2):
        await tracking.evaluate_flapping()
    assert await _open() == []
    assert notices == []
    # Still flapping: the acknowledged alert stays, unresolved.
    assert len(await db_module.list_flapping_alerts((flapping.ENTITY_METRIC,))) == 1


async def test_muted_device_raises_no_flapping_alert(notices):
    host = await _host()
    await _collect(host, "online")
    await db_module.create_topology_mute(
        "appgate", ORG, "entity", entity_type="device", entity_id="gw1", reason="lab", created_by="admin"
    )
    await _collect(host, "offline", "online", "offline", "online")
    assert await _open() == []
    assert notices == []


# ── With incident grouping on ────────────────────────────────────────────────


@pytest.fixture
def grouped_notices(notices, monkeypatch):
    """``notices`` with incident grouping on, as ``(event, metric, message)``."""
    sent: list[tuple[str, str, str]] = []

    async def created(event: dict) -> None:
        sent.append((event.get("event") or "raised", event["metric"], event["message"]))

    async def resolved(event: dict) -> None:
        sent.append(("resolved", event["metric"], event["message"]))

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", created)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", resolved)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", incidents.group_new_alert)
    monkeypatch.setitem(state.MONITORING_CONFIG, "incidents_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "incident_window_minutes", 10)
    return sent


async def _site_host() -> int:
    host = await _host()
    site = await db_module.create_geo_site("Site 1")
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE hosts SET site_id = ? WHERE id = ?", (site["id"], host))
        await db.commit()
    finally:
        await db.close()
    return host


async def _other_alerts(host_id: int, count: int) -> None:
    """``count`` open alerts of the host: two make an incident of their own."""
    for i in range(count):
        await db_module.create_monitoring_alert(host_id, None, "threshold", f"metric-{i}", "high", severity="warning")


def _down_notices(sent: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """The down alert's own notices and the incident notices that name it."""
    return [n for n in sent if n[1] == "host_down" or (n[0] == "incident" and "is down" in n[2].lower())]


@pytest.mark.parametrize("others", [1, 2], ids=["with-one-other-alert", "with-two-other-alerts"])
async def test_host_down_after_flapping_is_notified_from_an_incident(grouped_notices, others):
    host = await _site_host()
    await _poll(host, "ok")
    await _other_alerts(host, others)
    await _poll(host, "error", "ok", "error", "ok")
    (flap,) = [a for a in await db_module.get_monitoring_alerts(acknowledged=False) if a["metric"] == "host_flapping"]
    assert flap["incident_id"] is not None
    grouped_notices.clear()

    await _poll(host, "error", "ok", "error")
    assert grouped_notices == []
    await _age_history()
    await monitoring._evaluate_host_reachability([])
    assert "host_flapping" not in await _open()
    assert len(grouped_notices) == 1
    assert _down_notices(grouped_notices) == grouped_notices


async def test_host_flapping_resolved_by_a_person_while_down_is_notified_from_an_incident(grouped_notices):
    host = await _site_host()
    await _poll(host, "ok")
    await _other_alerts(host, 2)
    await _poll(host, "error", "ok", "error", "ok", "error")
    (flap,) = [a for a in await db_module.get_monitoring_alerts(acknowledged=False) if a["metric"] == "host_flapping"]
    assert flap["incident_id"] is not None
    grouped_notices.clear()

    assert await db_module.resolve_alerts_by_operator([flap["id"]], "admin") == 1
    for _ in range(2):  # the second pass adds nothing
        await monitoring._evaluate_host_reachability([])
    assert "host_down" in await _open()
    assert len(grouped_notices) == 1
    assert _down_notices(grouped_notices) == grouped_notices


async def test_collected_device_down_after_flapping_is_notified_from_an_incident(grouped_notices):
    host = await _site_host()
    await _collect(host, "online")
    await _other_alerts(host, 2)
    await _collect(host, "offline", "online", "offline", "online", "offline")
    grouped_notices.clear()
    await _age_history()
    await tracking.evaluate_flapping()
    assert [n[:2] for n in grouped_notices] == [("raised", _DOWN)]


async def test_interface_shut_and_enabled_is_not_flapping(notices):
    host = await _host()
    await _poll_port(host, "up", "admin_down", "up", "admin_down", "up")
    assert flapping.INTERFACE_METRIC not in await _open()


# ── Vendor alert feeds ───────────────────────────────────────────────────────


async def test_meraki_down_alert_of_a_flapping_device_is_not_notified(notices):
    org = await db_module.create_meraki_org("Example Retail", org_id=sample.ORG_ID, api_key="k")
    node = {"id": f"d:{sample.AP_SERIAL}", "kind": "wireless", "label": sample.AP_NAME, "serial": sample.AP_SERIAL}
    # Ends online, so only the flapping alert can hold the feed alert back.
    for status in ("online", "offline", "online", "offline", "online"):
        await tracking.record_snapshot_states("meraki", org["id"], {"nodes": [dict(node, status=status)], "sites": []})
    assert await _open() == [flapping.ENTITY_METRIC]
    notices.clear()

    event = meraki_alerts.from_webhook(sample.webhook_payload(), org_ref=org["id"])
    assert (await meraki_feed.ingest([event]))["alerted"] == 1
    (row,) = await db_module.list_meraki_alerts()
    assert (row["condition"], row["alert_via"]) == (meraki_alerts.DEVICE_DOWN, "topology")
    assert await _open() == [flapping.ENTITY_METRIC]
    assert notices == []
