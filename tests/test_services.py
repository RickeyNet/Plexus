"""Services (netcontrol/service_status.py, routes/db/services.py,
netcontrol/routes/services.py).

* pure logic - the status rule (required members, redundancy groups),
               member states from hosts, interfaces and probes, field
               validation, time-weighted uptime from status periods
* evaluation - member states from stored host states, interface tables
               and probes; history periods only on a change; status alerts
               as alert rows about the service (raised, replaced by a worse
               one, not repeated, a recovery notice when back up, none when
               unknown or deleted); the SLA status, its alert, escalation
               and recovery
* API        - monitoring reads, monitoring.write changes, admin-only
               evaluate, object scope, 400 / 404 / 409, detail history and
               daily

Invented names and documentation addresses only.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import poll_staleness, service_status as svc, synthetic_probes as sp
from netcontrol.routes import services as service_routes, topology_availability
from starlette.testclient import TestClient

from mcp_helpers import CsrfClient, admin_client, user_client

T0 = datetime(2026, 11, 20, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """Loops idle (monitoring off) and a recorder for the notices: raised
    and escalated alerts (the alert-created hook) and recoveries (the
    resolved hook, ``event: resolved``). Nothing goes to the channels
    directly."""
    sent: list[dict] = []

    async def _hook(alert: dict) -> None:
        sent.append(alert)

    async def _channels(event: dict) -> None:
        raise AssertionError(f"a service alert went to the channels without a row: {event}")

    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _hook)
    monkeypatch.setattr(topology_availability.notification_channels, "on_alert_created", _channels)
    return sent


async def _open_alerts(service_id: int) -> list[dict]:
    rows = await db.get_monitoring_alerts(limit=50, acknowledged=False, dedup_key=f"service:{service_id}")
    return sorted(rows, key=lambda r: r["dedup_key"])


# ── Pure logic ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "members, expected",
    [
        ([], "unknown"),
        ([("unknown", ""), ("unknown", "core")], "unknown"),
        ([("up", ""), ("up", "")], "up"),
        ([("up", ""), ("down", "")], "down"),
        ([("up", "core"), ("down", "core"), ("up", "")], "degraded"),
        ([("down", "core"), ("down", "core"), ("up", "")], "down"),
        ([("down", "core"), ("unknown", "core")], "degraded"),
        ([("up", ""), ("unknown", "")], "up"),
        ([("up", "a"), ("down", "a"), ("down", "b"), ("down", "b")], "down"),
    ],
)
def test_service_status_rule(members, expected):
    assert svc.service_status(members) == expected


def test_disabled_service_is_unknown():
    assert svc.service_status([("up", "")], enabled=False) == "unknown"


def test_member_states():
    assert svc.host_member_state("up") == ("up", "")
    assert svc.host_member_state("down")[0] == "down"
    assert svc.host_member_state(None) == ("unknown", "not polled yet")
    assert svc.host_member_state("unknown") == ("unknown", "not polled")
    table = [
        {"name": "TenGigabitEthernet1/0/1", "status": "up"},
        {"name": "Gi1/0/2", "status": "admin_down"},
        {"name": "Gi1/0/3", "status": "down"},
    ]
    assert svc.interface_member_state("up", table, "Te1/0/1") == ("up", "")
    assert svc.interface_member_state("up", table, "GigabitEthernet1/0/2") == ("down", "admin down")
    assert svc.interface_member_state("up", table, "gi1/0/3")[0] == "down"
    assert svc.interface_member_state("up", table, "Gi1/0/9") == ("unknown", "interface not found")
    assert svc.interface_member_state("up", [], "Gi1/0/1") == ("unknown", "no interface data")
    assert svc.interface_member_state("down", table, "Te1/0/1") == ("down", "host down")
    assert svc.probe_member_state({"status": "up", "enabled": True, "last_detail": "HTTP 200"}) == ("up", "HTTP 200")
    assert svc.probe_member_state({"status": "up", "enabled": False})[0] == "unknown"
    assert svc.probe_member_state(None)[0] == "unknown"


def test_validate_service():
    out = svc.validate_service(
        {
            "name": " Imaging backbone ",
            "members": [
                {"member_type": "host", "host_id": 3, "group_name": "core", "state": "ignored"},
                {"member_type": "host", "host_id": 3, "group_name": "core"},
                {"member_type": "interface", "host_id": 3, "if_name": "Te1/0/1"},
                {"member_type": "probe", "probe_id": 9, "host_id": 5},
            ],
        }
    )
    assert out["name"] == "Imaging backbone" and out["enabled"] is True and out["description"] == ""
    assert out["sla"]["window_days"] == 30 and out["sla"]["uptime_target_pct"] is None
    assert len(out["members"]) == 3  # the repeat is dropped
    assert out["members"][2] == {
        "member_type": "probe",
        "host_id": None,
        "if_name": "",
        "probe_id": 9,
        "group_name": "",
    }
    update = svc.validate_service({"sla": {"latency_target_ms": 50, "latency_warning_ms": 80}}, {"sla": out["sla"]})
    assert set(update) == {"sla"} and update["sla"]["latency_warning_ms"] == 80.0 and update["sla"]["window_days"] == 30


@pytest.mark.parametrize(
    "body, reason",
    [
        ({}, "name is required"),
        ({"name": "x" * 121}, "at most 120"),
        ({"name": "s", "description": "d" * 501}, "at most 500"),
        ({"name": "s", "enabled": 1}, "enabled"),
        ({"name": "s", "members": [{"member_type": "site"}]}, "member_type"),
        ({"name": "s", "members": [{"member_type": "host"}]}, "needs host_id"),
        ({"name": "s", "members": [{"member_type": "interface", "host_id": 1}]}, "needs if_name"),
        ({"name": "s", "members": [{"member_type": "probe"}]}, "needs probe_id"),
        ({"name": "s", "members": [{"member_type": "host", "host_id": 1, "group_name": "g" * 61}]}, "at most 60"),
        ({"name": "s", "members": [{"member_type": "host", "host_id": i} for i in range(1, 202)]}, "at most 200"),
        ({"name": "s", "sla": {"uptime_target_pct": 99.9}}, "together"),
        ({"name": "s", "sla": {"uptime_target_pct": 99.0, "uptime_warning_pct": 99.5}}, "at most uptime_target"),
        ({"name": "s", "sla": {"uptime_target_pct": 101, "uptime_warning_pct": 99}}, "0 to 100"),
        ({"name": "s", "sla": {"latency_target_ms": 50, "latency_warning_ms": 40}}, "at least latency_target"),
        ({"name": "s", "sla": {"latency_target_ms": 0, "latency_warning_ms": 40}}, "above 0"),
        ({"name": "s", "sla": {"window_days": 0}}, "window_days"),
        ({"name": "s", "sla": {"jitter_target_ms": 5}}, "unknown"),
    ],
)
def test_validate_service_refuses(body, reason):
    with pytest.raises(svc.ServiceValidationError, match=reason):
        svc.validate_service(body)


def _p(status: str, start: datetime, end: datetime | None) -> dict:
    return {"status": status, "started_at": start, "ended_at": end}


def test_time_weighted_uptime():
    h = timedelta(hours=1)
    periods = [
        _p("up", T0 - h, T0 + 2 * h),  # starts before the window
        _p("down", T0 + 2 * h, T0 + 3 * h),
        _p("degraded", T0 + 3 * h, T0 + 4 * h),
        # A gap of an hour with no state (the server was off).
        _p("up", T0 + 5 * h, None),
    ]
    out = svc.periods_uptime(periods, T0, T0 + 6 * h)
    assert out["down_seconds"] == 3600 and out["degraded_seconds"] == 3600 and out["unknown_seconds"] == 3600
    assert out["up_seconds"] == 3 * 3600
    assert out["uptime_pct"] == 80.0  # (3 + 1) / (3 + 1 + 1); unknown left out
    assert svc.periods_uptime([], T0, T0 + h)["uptime_pct"] is None
    daily = svc.daily_uptime(periods, T0 - timedelta(days=1) + 12 * h, T0 + 6 * h)
    assert [d["day"] for d in daily] == ["2026-11-19", "2026-11-20"]
    assert daily[0]["uptime_pct"] == 100.0 and daily[1]["uptime_pct"] == 80.0
    assert svc.daily_uptime([], T0, T0 + h) == [{"day": "2026-11-20", "uptime_pct": None}]


def test_iso_z():
    assert svc.iso_z("2026-11-30 10:00:00.123456+00") == "2026-11-30T10:00:00Z"
    assert svc.iso_z("2026-11-30 10:00:00") == "2026-11-30T10:00:00Z"
    assert svc.iso_z(None) is None


# ── Evaluation ───────────────────────────────────────────────────────────────


async def _host(group_id: int, name: str, address: str, state_: str | None = None) -> int:
    host_id = await db.add_host(group_id, name, address)
    if state_:
        await db.record_availability_transitions_batch([(host_id, "host", "", "unknown", state_, None)])
    return host_id


async def _probe(name: str, status: str) -> int:
    fields = sp.validate_probe({"name": name, "probe_type": "icmp", "target": "192.0.2.50"})
    probe_id = await db.create_synthetic_probe(fields)
    result = sp.check_result(status, "HTTP 200" if status == "up" else "timeout", latency_ms=20.0)
    await db.record_synthetic_probe_check(
        probe_id, result, {"status": status, "last_detail": result["detail"]}, datetime.now(UTC)
    )
    return probe_id


async def _service(name: str, members: list[dict], **fields) -> int:
    values = svc.validate_service({"name": name, "members": members, **fields})
    return await db.create_service(values, created_by="tester")


async def test_evaluation_from_hosts_interfaces_and_probes(_quiet):
    await db.init_db()
    group_id = await db.create_group("core")
    core1 = await _host(group_id, "core-sw-1", "192.0.2.1", "up")
    core2 = await _host(group_id, "core-sw-2", "192.0.2.2", "up")
    await db.create_monitoring_poll(
        core1,
        if_details=json.dumps(
            [
                {"if_index": 1, "name": "TenGigabitEthernet1/0/1", "status": "up"},
                {"if_index": 2, "name": "Gi1/0/2", "status": "admin_down"},
            ]
        ),
    )
    probe_id = await _probe("Portal", "up")
    service_id = await _service(
        "Imaging backbone",
        [
            {"member_type": "host", "host_id": core1, "group_name": "core"},
            {"member_type": "host", "host_id": core2, "group_name": "core"},
            {"member_type": "interface", "host_id": core1, "if_name": "Te1/0/1"},
            {"member_type": "probe", "probe_id": probe_id},
        ],
    )
    result = await service_routes.evaluate_services()
    assert result["services"] == 1 and result["changed"] == 1 and result["evaluated_at"].endswith("Z")
    service = await db.get_service(service_id)
    assert service["status"] == "up"
    assert [(m["member_type"], m["state"]) for m in service["members"]] == [
        ("host", "up"),
        ("host", "up"),
        ("interface", "up"),
        ("probe", "up"),
    ]
    assert service["members"][3]["detail"] == "HTTP 200"
    # Nothing changed: no new period, nothing written.
    assert (await service_routes.evaluate_services())["changed"] == 0
    history = await db.get_service_history(service_id)
    assert [h["status"] for h in history] == ["up", "unknown"] and history[0]["ended_at"] is None
    assert _quiet == []

    # One core switch down: degraded (redundancy group), a warning.
    await db.record_availability_transitions_batch([(core2, "host", "", "up", "down", None)])
    await service_routes.evaluate_services()
    assert (await db.get_service(service_id))["status"] == "degraded"
    assert [(e["metric"], e["severity"]) for e in _quiet] == [("service_degraded", "warning")]
    assert _quiet[0]["host_id"] is None and _quiet[0]["dedup_key"] == f"service:{service_id}:status"
    assert (_quiet[0]["subject_kind"], _quiet[0]["subject_ref"]) == ("service", str(service_id))
    [row] = await _open_alerts(service_id)
    assert (row["host_id"], row["subject_kind"], row["subject_name"]) == (None, "service", "Imaging backbone")
    await service_routes.evaluate_services()
    assert len(_quiet) == 1  # not repeated

    # The interface goes admin down: a required member is down, escalated.
    await db.create_monitoring_poll(
        core1, if_details=json.dumps([{"if_index": 1, "name": "TenGigabitEthernet1/0/1", "status": "admin_down"}])
    )
    await service_routes.evaluate_services()
    service = await db.get_service(service_id)
    assert service["status"] == "down" and service["members"][2]["detail"] == "admin down"
    assert [(e["metric"], e["severity"]) for e in _quiet][-1] == ("service_down", "critical")
    assert "core-sw-1 Te1/0/1" in _quiet[-1]["message"] and "event" not in _quiet[-1]
    # The warning made way (closed without a notice): one open status alert.
    [row] = await _open_alerts(service_id)
    assert (row["metric"], row["severity"]) == ("service_down", "critical")

    # Everything back: up, a recovery notice, the next problem alerts again.
    await db.record_availability_transitions_batch([(core2, "host", "", "down", "up", None)])
    await db.create_monitoring_poll(
        core1, if_details=json.dumps([{"if_index": 1, "name": "TenGigabitEthernet1/0/1", "status": "up"}])
    )
    await service_routes.evaluate_services()
    assert (await db.get_service(service_id))["status"] == "up" and len(_quiet) == 3
    assert (_quiet[-1]["event"], _quiet[-1]["metric"]) == ("resolved", "service_down")
    assert _quiet[-1]["resolved_by"] == service_routes.RECOVERED_BY and await _open_alerts(service_id) == []
    await db.record_availability_transitions_batch([(core1, "host", "", "up", "down", None)])
    await service_routes.evaluate_services()
    assert (await db.get_service(service_id))["status"] == "down" and len(_quiet) == 4
    statuses = [h["status"] for h in await db.get_service_history(service_id)]
    assert statuses == ["down", "up", "down", "degraded", "up", "unknown"]


async def test_a_down_host_no_longer_polled_keeps_its_service_down(_quiet):
    await db.init_db()
    group_id = await db.create_group("core")
    down_host = await _host(group_id, "core-sw-7", "192.0.2.7", "down")
    up_host = await _host(group_id, "core-sw-8", "192.0.2.8", "up")
    down_service = await _service("Down core", [{"member_type": "host", "host_id": down_host}])
    up_service = await _service("Up core", [{"member_type": "host", "host_id": up_host}])
    await service_routes.evaluate_services()
    assert (await db.get_service(down_service))["status"] == "down" and len(_quiet) == 1

    # Both stop being polled: the staleness check records them unknown.
    await poll_staleness.mark_unknown({down_host: None, up_host: None}, {down_host: 300.0, up_host: 300.0}, 10_000.0)
    await service_routes.evaluate_services()
    down = await db.get_service(down_service)
    assert down["status"] == "down" and down["members"][0]["detail"] == "host down"
    assert len(_quiet) == 1  # no new service-down alert, the level is kept
    up = await db.get_service(up_service)
    assert up["status"] == "unknown" and up["members"][0]["detail"] == "not polled"


async def test_disabled_and_empty_services_are_unknown():
    await db.init_db()
    group_id = await db.create_group("core")
    host = await _host(group_id, "edge-1", "192.0.2.9", "up")
    disabled = await _service("Off", [{"member_type": "host", "host_id": host}], enabled=False)
    empty = await _service("Empty", [])
    await service_routes.evaluate_services()
    assert (await db.get_service(disabled))["status"] == "unknown"
    assert (await db.get_service(empty))["status"] == "unknown"


async def test_sla_status_and_alert(_quiet):
    await db.init_db()
    group_id = await db.create_group("core")
    host = await _host(group_id, "edge-1", "192.0.2.9", "up")
    probe_id = await _probe("Portal", "up")
    service_id = await _service(
        "Portal service",
        [{"member_type": "host", "host_id": host}, {"member_type": "probe", "probe_id": probe_id}],
        sla={
            "uptime_target_pct": 99.9,
            "uptime_warning_pct": 98.0,
            "latency_target_ms": 10,
            "latency_warning_ms": 15,
            "window_days": 7,
        },
    )
    now = datetime.now(UTC)
    # A period of 2 hours down a day ago, the rest up.
    conn = await db.get_db()
    try:
        await conn.execute("DELETE FROM service_status_history WHERE service_id = ?", (service_id,))
        for status, start, end in (
            ("up", now - timedelta(days=7), now - timedelta(days=1)),
            ("down", now - timedelta(days=1), now - timedelta(days=1) + timedelta(hours=2)),
            ("up", now - timedelta(days=1) + timedelta(hours=2), None),
        ):
            await conn.execute(
                "INSERT INTO service_status_history (service_id, status, started_at, ended_at) VALUES (?, ?, ?, ?)",
                (service_id, status, start, end),
            )
        await conn.execute("UPDATE services SET status = 'up' WHERE id = ?", (service_id,))
        await conn.commit()
    finally:
        await conn.close()
    await service_routes.evaluate_services(sla=True)
    service = await db.get_service(service_id)
    assert service["sla_status"]["uptime"]["status"] == "warn"  # 98.8% of the known time
    assert 98.0 < service["sla_status"]["uptime"]["value"] < 99.0
    assert service["sla_status"]["latency"] == {"status": "breach", "value": 20.0}
    sla_alerts = [e for e in _quiet if e["alert_type"] == "sla_breach"]
    assert {(e["metric"], e["severity"], e["dedup_key"]) for e in sla_alerts} == {
        ("sla_uptime", "warning", f"service:{service_id}:sla:uptime"),
        ("sla_latency", "critical", f"service:{service_id}:sla:latency"),
    }
    await service_routes.evaluate_services(sla=True)
    assert len([e for e in _quiet if e["alert_type"] == "sla_breach"]) == 2  # not repeated
    assert {r["dedup_key"] for r in await _open_alerts(service_id)} == {
        f"service:{service_id}:sla:latency",
        f"service:{service_id}:sla:uptime",
    }
    availability = (await service_routes._availability([service], 7, datetime.now(UTC)))[service_id]
    assert availability["latency_avg_ms"] == 20.0 and availability["packet_loss_avg_pct"] is None
    assert 7000 < availability["down_seconds"] <= 7200


async def test_sla_escalation_recovery_and_removed_target(_quiet):
    """A warning SLA alert that turns into a breach is escalated (one
    escalated notice); met again it resolves with a recovery notice; a
    removed target resolves it without one."""
    await db.init_db()
    group_id = await db.create_group("core")
    host = await _host(group_id, "edge-3", "192.0.2.11", "up")
    probe_id = await _probe("Portal", "up")
    sla = {"latency_target_ms": 10, "latency_warning_ms": 25, "window_days": 7}
    service_id = await _service(
        "Latency service",
        [{"member_type": "host", "host_id": host}, {"member_type": "probe", "probe_id": probe_id}],
        sla=sla,
    )
    service = await db.get_service(service_id)
    key = f"service:{service_id}:sla:latency"
    values = {"latency_avg_ms": 20.0}

    async def _availability(services, days, now):
        return {int(s["id"]): {"uptime_pct": None, **values} for s in services}

    import unittest.mock as mock

    with mock.patch.object(service_routes, "_availability", _availability):
        await service_routes.evaluate_services(sla=True)
        assert [(e["metric"], e["severity"]) for e in _quiet] == [("sla_latency", "warning")]
        values["latency_avg_ms"] = 30.0
        await service_routes.evaluate_services(sla=True)
        assert (_quiet[-1].get("event"), _quiet[-1]["severity"]) == ("escalated", "critical")
        [row] = await _open_alerts(service_id)
        assert (row["dedup_key"], row["severity"]) == (key, "critical")
        values["latency_avg_ms"] = 5.0
        await service_routes.evaluate_services(sla=True)
        assert (_quiet[-1]["event"], _quiet[-1]["dedup_key"]) == ("resolved", key)
        assert await _open_alerts(service_id) == []

        # Missed again, then the target is removed: closed with no notice.
        values["latency_avg_ms"] = 30.0
        await service_routes.evaluate_services(sla=True)
        assert len(await _open_alerts(service_id)) == 1
        sent = len(_quiet)
        await db.update_service(
            service_id,
            svc.validate_service(
                {"sla": {"latency_target_ms": None, "latency_warning_ms": None, "window_days": 7}}, service
            ),
        )
        await service_routes.evaluate_services(sla=True)
        assert await _open_alerts(service_id) == [] and len(_quiet) == sent


async def test_unknown_and_deleted_services_close_their_alerts_silently(_quiet, monkeypatch):
    await db.init_db()
    group_id = await db.create_group("core")
    host = await _host(group_id, "edge-4", "192.0.2.12", "down")
    service_id = await _service("Quiet service", [{"member_type": "host", "host_id": host}])
    await service_routes.evaluate_services()
    assert len(await _open_alerts(service_id)) == 1 and len(_quiet) == 1
    # The host stops being polled: still down (level kept). Disabled: unknown.
    conn = await db.get_db()
    try:
        await conn.execute("UPDATE services SET enabled = 0 WHERE id = ?", (service_id,))
        await conn.commit()
    finally:
        await conn.close()
    await service_routes.evaluate_services()
    assert (await db.get_service(service_id))["status"] == "unknown"
    assert await _open_alerts(service_id) == [] and len(_quiet) == 1  # no recovery notice

    other = await _service("Doomed service", [{"member_type": "host", "host_id": host}])
    await service_routes.evaluate_services()
    assert len(await _open_alerts(other)) == 1 and len(_quiet) == 2
    await db.delete_service(other)
    await service_routes._resolve_alerts(other, service_routes.DELETED_RESOLVED_BY, notify=False)
    assert await _open_alerts(other) == [] and len(_quiet) == 2


async def test_suppression_silences_status_and_sla_alerts(_quiet):
    """A global suppression of a service alert's metric keeps it from the
    channels; once it ends, the status alert is sent at the next pass."""
    await db.init_db()
    group_id = await db.create_group("core")
    host = await _host(group_id, "edge-2", "192.0.2.10", "down")
    service_id = await _service(
        "Muted service",
        [{"member_type": "host", "host_id": host}],
        sla={"uptime_target_pct": 99.9, "uptime_warning_pct": 98.0, "window_days": 7},
    )
    now = datetime.now(UTC)
    conn = await db.get_db()
    try:
        await conn.execute("DELETE FROM service_status_history WHERE service_id = ?", (service_id,))
        await conn.execute(
            "INSERT INTO service_status_history (service_id, status, started_at, ended_at) VALUES (?, ?, ?, ?)",
            (service_id, "down", now - timedelta(days=1), None),
        )
        await conn.execute("UPDATE services SET status = 'down' WHERE id = ?", (service_id,))
        await conn.commit()
    finally:
        await conn.close()
    suppression = await db.create_alert_suppression("change", "2099-01-01 00:00:00", metric="service_down")
    await db.create_alert_suppression("change", "2099-01-01 00:00:00", metric="sla_uptime")
    result = await service_routes.evaluate_services(sla=True)
    assert (await db.get_service(service_id))["status"] == "down"
    assert (await db.get_service(service_id))["sla_status"]["uptime"]["status"] == "breach"
    assert result["alerts"] == 0 and result["sla_alerts"] == 0
    assert _quiet == []

    await db.delete_alert_suppression(suppression)
    await service_routes.evaluate_services()
    assert [(e["alert_type"], e["metric"]) for e in _quiet] == [("service_status", "service_down")]


async def test_deleted_host_and_probe_remove_their_members():
    await db.init_db()
    group_id = await db.create_group("core")
    host = await _host(group_id, "edge-1", "192.0.2.9", "up")
    probe_id = await _probe("Portal", "up")
    service_id = await _service(
        "S", [{"member_type": "host", "host_id": host}, {"member_type": "probe", "probe_id": probe_id}]
    )
    await db.delete_synthetic_probe(probe_id)
    await db.remove_host(host)
    assert (await db.get_service(service_id))["members"] == []


async def test_history_purge():
    await db.init_db()
    service_id = await _service("S", [])
    conn = await db.get_db()
    try:
        old = datetime.now(UTC) - timedelta(days=500)
        await conn.execute(
            "INSERT INTO service_status_history (service_id, status, started_at, ended_at) VALUES (?, 'up', ?, ?)",
            (service_id, old, old + timedelta(hours=1)),
        )
        await conn.commit()
    finally:
        await conn.close()
    assert await db.purge_service_history(365) == 1
    assert [h["status"] for h in await db.get_service_history(service_id)] == ["unknown"]


# ── API ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


def _group_host(admin, group: str, name: str, address: str) -> tuple[int, int]:
    resp = admin.post("/api/inventory", json={"name": group})
    assert resp.status_code == 201, resp.text
    group_id = int(resp.json()["id"])
    resp = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": address})
    assert resp.status_code == 201, resp.text
    return group_id, int(resp.json()["id"])


def _scoped(admin, name: str, grants: list[tuple[int, bool]], features: list[str]) -> CsrfClient:
    access = {
        "name": f"{name} access",
        "feature_keys": features,
        "object_scope": "groups",
        "inventory_scopes": [{"inventory_group_id": g, "can_write": w} for g, w in grants],
    }
    group = admin.post("/api/admin/access-groups", json=access)
    assert group.status_code == 201, group.text
    resp = admin.post(
        "/api/admin/users", json={"username": name, "password": "password123", "group_ids": [group.json()["id"]]}
    )
    assert resp.status_code == 201, resp.text
    client = TestClient(admin.raw.app, raise_server_exceptions=False)
    login = client.post("/api/auth/login", json={"username": name, "password": "password123"})
    assert login.status_code == 200, login.text
    return CsrfClient(client, login.json()["csrf_token"])


def test_service_api_round_trip(admin):
    _group, host = _group_host(admin, "core", "core-sw-1", "192.0.2.1")
    probe = admin.post(
        "/api/monitoring/probes", json={"name": "Portal health page", "probe_type": "icmp", "target": "192.0.2.80"}
    ).json()
    body = {
        "name": "Imaging backbone",
        "members": [
            {"member_type": "host", "host_id": host, "group_name": "core"},
            {"member_type": "interface", "host_id": host, "if_name": "Te1/0/1"},
            {"member_type": "probe", "probe_id": probe["id"]},
        ],
        "sla": {"uptime_target_pct": 99.9, "uptime_warning_pct": 99.5},
    }
    created = admin.post("/api/monitoring/services", json=body)
    assert created.status_code == 201, created.text
    service = created.json()
    assert service["status"] == "unknown" and service["created_by"] == "admin"
    assert [m["hostname"] for m in service["members"]] == ["core-sw-1", "core-sw-1", None]
    assert service["members"][2]["probe_name"] == "Portal health page"
    assert service["members"][1]["detail"] == "not polled yet" or service["members"][1]["state"] == "unknown"
    assert service["sla"] == {
        "uptime_target_pct": 99.9,
        "uptime_warning_pct": 99.5,
        "latency_target_ms": None,
        "latency_warning_ms": None,
        "window_days": 30,
    }
    assert service["sla_status"] == {
        "uptime": {"status": "no_data", "value": None},
        "latency": {"status": "no_data", "value": None},
    }
    assert set(service["availability"]) == {
        "days",
        "uptime_pct",
        "latency_avg_ms",
        "packet_loss_avg_pct",
        "down_seconds",
        "degraded_seconds",
        "unknown_seconds",
    }
    assert admin.post("/api/monitoring/services", json={**body, "name": "imaging BACKBONE"}).status_code == 409
    bad = admin.post(
        "/api/monitoring/services", json={"name": "x", "members": [{"member_type": "host", "host_id": 99999}]}
    )
    assert bad.status_code == 400 and "no such inventory host" in bad.text
    assert admin.post("/api/monitoring/services", json={"name": "y", "sla": {"window_days": 0}}).status_code == 400
    admin.post("/api/monitoring/services", json={"name": "Another"})
    listed = admin.get("/api/monitoring/services?days=7").json()["services"]
    assert [s["name"] for s in listed] == ["Another", "Imaging backbone"]
    assert listed[1]["availability"]["days"] == 7

    detail = admin.get(f"/api/monitoring/services/{service['id']}?days=3").json()
    assert detail["history"][0]["status"] == "unknown" and detail["history"][0]["ended_at"] is None
    assert len(detail["daily"]) == 4 and detail["daily"][0]["uptime_pct"] is None
    assert admin.get("/api/monitoring/services/99999").status_code == 404
    assert admin.get(f"/api/monitoring/services/{service['id']}?days=366").status_code in (400, 422)

    updated = admin.put(f"/api/monitoring/services/{service['id']}", json={"description": "PACS", "members": []})
    assert updated.status_code == 200 and updated.json()["description"] == "PACS" and updated.json()["members"] == []
    assert updated.json()["sla"]["uptime_target_pct"] == 99.9
    assert admin.put(f"/api/monitoring/services/{service['id']}", json={"name": "Another"}).status_code == 409
    evaluated = admin.post("/api/monitoring/services/evaluate")
    assert evaluated.status_code == 200 and evaluated.json()["services"] == 2
    assert admin.delete(f"/api/monitoring/services/{service['id']}").status_code == 200
    assert admin.delete(f"/api/monitoring/services/{service['id']}").status_code == 404
    actions = {e.get("action") for e in admin.get("/api/admin/audit-events?limit=100").json()}
    assert {"service.created", "service.updated", "service.deleted", "service.evaluated"} <= actions


def test_service_permissions(admin):
    _group, host = _group_host(admin, "core", "core-sw-1", "192.0.2.1")
    reader = user_client(admin, "svc-reader", features=["monitoring"])
    writer = user_client(admin, "svc-writer", features=["monitoring", "monitoring.write"])
    body = {"name": "S", "members": [{"member_type": "host", "host_id": host}]}
    assert reader.post("/api/monitoring/services", json=body).status_code == 403
    created = writer.post("/api/monitoring/services", json=body)
    assert created.status_code == 201, created.text
    service_id = created.json()["id"]
    assert reader.get("/api/monitoring/services").status_code == 200
    assert reader.put(f"/api/monitoring/services/{service_id}", json={"description": "x"}).status_code == 403
    assert writer.put(f"/api/monitoring/services/{service_id}", json={"description": "x"}).status_code == 200
    assert writer.post("/api/monitoring/services/evaluate").status_code == 403
    assert writer.delete(f"/api/monitoring/services/{service_id}").status_code == 200


def test_service_object_scope(admin):
    group_a, host_a = _group_host(admin, "site-a", "edge-a", "192.0.2.21")
    group_b, host_b = _group_host(admin, "site-b", "edge-b", "198.51.100.22")
    probe_a = admin.post(
        "/api/monitoring/probes", json={"name": "pa", "probe_type": "icmp", "target": "192.0.2.21", "host_id": host_a}
    ).json()
    hostless = admin.post("/api/monitoring/probes", json={"name": "pn", "probe_type": "icmp", "target": "192.0.2.5"})
    ids = {}
    for name, members in (
        ("on-a", [{"member_type": "host", "host_id": host_a}, {"member_type": "probe", "probe_id": probe_a["id"]}]),
        ("mixed", [{"member_type": "host", "host_id": host_a}, {"member_type": "host", "host_id": host_b}]),
        ("hostless-probe", [{"member_type": "probe", "probe_id": hostless.json()["id"]}]),
        ("empty", []),
    ):
        resp = admin.post("/api/monitoring/services", json={"name": name, "members": members})
        assert resp.status_code == 201, resp.text
        ids[name] = resp.json()["id"]
    features = ["monitoring", "monitoring.write"]
    reader = _scoped(admin, "scoped-a-read", [(group_a, False)], features)
    assert [s["name"] for s in reader.get("/api/monitoring/services").json()["services"]] == ["on-a"]
    assert reader.get(f"/api/monitoring/services/{ids['on-a']}").status_code == 200
    for hidden in ("mixed", "hostless-probe", "empty"):
        assert reader.get(f"/api/monitoring/services/{ids[hidden]}").status_code == 404
        assert reader.put(f"/api/monitoring/services/{ids[hidden]}", json={"description": "x"}).status_code == 404
    assert reader.put(f"/api/monitoring/services/{ids['on-a']}", json={"description": "x"}).status_code == 403
    assert reader.delete(f"/api/monitoring/services/{ids['on-a']}").status_code == 403

    writer = _scoped(admin, "scoped-a-write", [(group_a, True), (group_b, False)], features)
    assert writer.put(f"/api/monitoring/services/{ids['on-a']}", json={"description": "x"}).status_code == 200
    # A new member it can read but not change: 403; one it cannot read: 400.
    add_b = {"members": [{"member_type": "host", "host_id": host_a}, {"member_type": "host", "host_id": host_b}]}
    assert writer.put(f"/api/monitoring/services/{ids['on-a']}", json=add_b).status_code == 403
    assert writer.post("/api/monitoring/services", json={"name": "n", "members": []}).status_code == 403
    hidden_probe = {"name": "n", "members": [{"member_type": "probe", "probe_id": hostless.json()["id"]}]}
    assert writer.post("/api/monitoring/services", json=hidden_probe).status_code == 400
    mine = {"name": "mine", "members": [{"member_type": "interface", "host_id": host_a, "if_name": "Gi1/0/1"}]}
    assert writer.post("/api/monitoring/services", json=mine).status_code == 201
    assert writer.delete(f"/api/monitoring/services/{ids['mixed']}").status_code == 403


async def test_migration_0155_is_idempotent():
    import importlib

    migration = importlib.import_module("routes.migrations.0155_probes_and_services")
    await db.init_db()
    conn = await db.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)
        cursor = await conn.execute(
            """SELECT table_name FROM information_schema.tables
               WHERE table_name IN ('synthetic_probes', 'synthetic_probe_results', 'synthetic_probe_daily',
                                    'services', 'service_members', 'service_status_history')"""
        )
        assert len(await cursor.fetchall()) == 6
    finally:
        await conn.close()
    assert migration.VERSION == 155
