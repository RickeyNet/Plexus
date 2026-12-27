"""Flapping alerts (``netcontrol.flapping``): polled hosts and collected devices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol import flapping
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


async def test_muted_device_raises_no_flapping_alert(notices):
    host = await _host()
    await _collect(host, "online")
    await db_module.create_topology_mute(
        "appgate", ORG, "entity", entity_type="device", entity_id="gw1", reason="lab", created_by="admin"
    )
    await _collect(host, "offline", "online", "offline", "online")
    assert await _open() == []
    assert notices == []
