"""The poll alert lifecycle.

* auto-resolve - cpu / memory / interface_down / vpn_down and rule alerts
                 resolve at the first poll that read the value and found
                 the condition gone; a value not read resolves nothing
* hold         - an acknowledged alert whose condition is still there
                 counts on, without a new alert or notification, until
                 it clears
* cooldown     - an alert auto-resolved less than the cooldown ago opens
                 again instead of a new one
* rules        - ``consecutive``, a rule removed resolves its alerts,
                 per-rule escalation
* events       - route churn resolves an hour after the last change
* SLA          - a target met again resolves its alert, a host's and a
                 topology entity's alike; no data resolves nothing
* baseline     - a value back in its band resolves the deviation alert;
                 no baseline for the hour resolves nothing; cooldown and
                 hold as the poll alerts
* one resolve  - the security event alerts resolve with the same statement
* migration    - 0150 backfills cleared_at
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring
from netcontrol.routes.monitoring import (
    _evaluate_alerts_for_poll,
    _resolve_expired_poll_events,
    _run_alert_escalation,
    evaluate_sla_targets,
)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """Fresh rule streaks, a notification hook that records, and fixed
    thresholds and cooldown."""
    sent: list[dict] = []

    async def _hook(alert: dict) -> None:
        sent.append(alert)

    monkeypatch.setattr(monitoring, "_RULE_STREAKS", {})
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setitem(state.MONITORING_CONFIG, "cpu_threshold", 90)
    monkeypatch.setitem(state.MONITORING_CONFIG, "memory_threshold", 90)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    return sent


async def _host() -> tuple[int, int]:
    await db_module.init_db()
    group_id = await db_module.create_group("lifecycle")
    host_id = await db_module.add_host(group_id, "edge-1", "192.0.2.10")
    return group_id, host_id


def _poll(host_id: int, **overrides) -> dict:
    base = {
        "host_id": host_id,
        "poll_status": "ok",
        "cpu_percent": 10.0,
        "memory_percent": 20.0,
        "if_up_count": 1,
        "if_down_count": 0,
        "if_details": [{"if_index": 1, "name": "Gi0/1", "status": "up"}],
        "vpn_tunnels_down": 0,
        "vpn_details": [],
        "vpn_read": True,
        "route_count": 10,
        "routes_read": True,
        "uptime_seconds": 1000,
    }
    base.update(overrides)
    return base


async def _evaluate(host_id: int, group_id: int, rules: list[dict] | None = None, **overrides) -> int:
    poll_id = await db_module.create_monitoring_poll(host_id)
    return await _evaluate_alerts_for_poll(_poll(host_id, **overrides), poll_id, group_id, rules or [])


async def _alerts(host_id: int) -> list[dict]:
    return sorted(await db_module.get_monitoring_alerts(host_id=host_id), key=lambda a: a["id"])


async def _sql(sql: str, params: tuple = ()) -> None:
    conn = await db_module.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


# ── auto-resolve ─────────────────────────────────────────────────────────────


async def test_cpu_alert_resolves_when_a_poll_reads_it_below_the_threshold():
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    await _evaluate(host_id, group_id, cpu_percent=40.0)
    [alert] = await _alerts(host_id)
    assert alert["acknowledged"] == 1 and alert["acknowledged_by"] == "auto-resolved"
    assert alert["cleared_at"] and alert["still_active"] == 0


@pytest.mark.parametrize(
    "unread",
    [
        {"cpu_percent": None},
        {"poll_status": "error", "cpu_percent": 40.0},
    ],
)
async def test_a_poll_that_did_not_read_the_value_resolves_nothing(unread):
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    await _evaluate(host_id, group_id, **unread)
    [alert] = await _alerts(host_id)
    assert alert["acknowledged"] == 0 and alert["cleared_at"] is None


async def test_interfaces_resolve_only_from_an_interface_table():
    group_id, host_id = await _host()
    down = [{"if_index": 1, "name": "Gi0/1", "status": "down"}]
    await _evaluate(host_id, group_id, if_down_count=1, if_up_count=0, if_details=down)
    # No interface table (the SNMP walk gave none): its 0 is not a reading.
    await _evaluate(host_id, group_id, if_down_count=0, if_up_count=0, if_details=[])
    assert (await _alerts(host_id))[0]["acknowledged"] == 0
    await _evaluate(host_id, group_id)
    assert (await _alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


async def test_vpn_resolves_only_from_a_cli_read():
    group_id, host_id = await _host()
    down = [{"peer": "198.51.100.7", "status": "down"}]
    await _evaluate(host_id, group_id, vpn_tunnels_down=1, vpn_details=down)
    await _evaluate(host_id, group_id, vpn_read=False)
    assert (await _alerts(host_id))[0]["acknowledged"] == 0
    await _evaluate(host_id, group_id, vpn_read=True)
    assert (await _alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


async def test_metric_read_tells_a_real_zero_from_an_unread_one():
    assert monitoring._metric_read_from_poll(_poll(1, vpn_read=False), "vpn_down") is None
    assert monitoring._metric_read_from_poll(_poll(1), "vpn_down") == 0.0
    assert monitoring._metric_read_from_poll(_poll(1, if_details=[]), "interface_down") is None
    assert monitoring._metric_read_from_poll(_poll(1, routes_read=False), "route_count") is None
    assert monitoring._metric_read_from_poll(_poll(1, poll_status="error"), "cpu") is None
    # The value for firing is unchanged.
    assert monitoring._metric_value_from_poll(_poll(1, vpn_read=False), "vpn_down") == 0.0


async def test_a_poll_reads_the_hosts_alert_keys_at_most_once(monkeypatch):
    group_id, host_id = await _host()
    calls: list[int] = []
    real = db_module.list_open_monitoring_alert_keys

    async def _counting(*args, **kwargs):
        calls.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(db_module, "list_open_monitoring_alert_keys", _counting)
    await _evaluate(host_id, group_id, cpu_percent=95.0, memory_percent=95.0)
    await _evaluate(host_id, group_id)
    assert len(calls) <= 2
    assert all(a["acknowledged_by"] == "auto-resolved" for a in await _alerts(host_id))


# ── hold until it clears ─────────────────────────────────────────────────────


async def test_an_acknowledged_alert_is_held_until_its_condition_clears(_quiet):
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    [alert] = await _alerts(host_id)
    assert len(_quiet) == 1
    await db_module.acknowledge_monitoring_alert(alert["id"], "operator")

    # Still high: the same alert counts on, acknowledged, and nobody is told.
    await _evaluate(host_id, group_id, cpu_percent=96.0)
    [held] = await _alerts(host_id)
    assert held["id"] == alert["id"] and held["occurrence_count"] == 2
    assert held["acknowledged"] == 1 and held["acknowledged_by"] == "operator"
    assert held["still_active"] == 1 and held["cleared_at"] is None
    assert len(_quiet) == 1

    # It clears: the acknowledgement stays, the alert is no longer active.
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    [cleared] = await _alerts(host_id)
    assert cleared["acknowledged_by"] == "operator" and cleared["cleared_at"] and cleared["still_active"] == 0

    # Back again: a new alert, notified.
    await _evaluate(host_id, group_id, cpu_percent=97.0)
    assert len(await _alerts(host_id)) == 2 and len(_quiet) == 2


async def test_callers_without_the_parameters_behave_as_before(_quiet):
    _, host_id = await _host()
    key = f"{host_id}:syslog:test"

    async def _raise() -> int:
        return await db_module.create_monitoring_alert(
            host_id=host_id, poll_id=None, alert_type="syslog", metric="syslog", message="m", dedup_key=key
        )

    first = await _raise()
    await db_module.acknowledge_monitoring_alert(first, "operator")
    second = await _raise()
    await db_module.resolve_monitoring_alerts(key)
    third = await _raise()
    assert len({first, second, third}) == 3 and len(_quiet) == 3
    assert all(a["still_active"] == 0 for a in await _alerts(host_id))


# ── cooldown ─────────────────────────────────────────────────────────────────


async def test_an_alert_back_within_the_cooldown_reopens(monkeypatch, _quiet):
    group_id, host_id = await _host()
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 15)
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    [alert] = await _alerts(host_id)
    assert alert["acknowledged"] == 0 and alert["cleared_at"] is None and alert["occurrence_count"] == 2
    assert len(_quiet) == 1

    # Cleared longer ago than the cooldown: a new alert.
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    await _sql("UPDATE monitoring_alerts SET cleared_at = datetime('now', '-20 minutes') WHERE id = ?", (alert["id"],))
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    assert len(await _alerts(host_id)) == 2 and len(_quiet) == 2


async def test_cooldown_zero_opens_a_new_alert_every_time(_quiet):
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    assert len(await _alerts(host_id)) == 2 and len(_quiet) == 2


# ── rules ────────────────────────────────────────────────────────────────────


async def _rule(**fields) -> dict:
    values = {"name": "many routes", "metric": "route_count", "operator": ">=", "value": 100.0, **fields}
    rule_id = await db_module.create_alert_rule(**values)
    return await db_module.get_alert_rule(rule_id)


async def test_a_rule_fires_after_consecutive_polls_and_resolves(_quiet):
    group_id, host_id = await _host()
    rule = await _rule(consecutive=3, cooldown_minutes=0)
    for _ in range(2):
        await _evaluate(host_id, group_id, [rule], route_count=150)
    assert await _alerts(host_id) == []
    # A poll that read no routes neither breaks nor extends the streak.
    await _evaluate(host_id, group_id, [rule], route_count=0, routes_read=False)
    assert await _alerts(host_id) == []
    await _evaluate(host_id, group_id, [rule], route_count=150)
    [alert] = await _alerts(host_id)
    assert alert["rule_id"] == rule["id"] and alert["dedup_key"] == f"{host_id}:route_count:rule:{rule['id']}"

    # Read below the value: resolved, and the streak starts again.
    await _evaluate(host_id, group_id, [rule], route_count=50)
    assert (await _alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"
    await _evaluate(host_id, group_id, [rule], route_count=150)
    assert len(await _alerts(host_id)) == 1


async def test_a_rule_removed_resolves_its_alerts():
    group_id, host_id = await _host()
    rule = await _rule()
    await _evaluate(host_id, group_id, [rule], route_count=150)
    # Disabled or deleted: no longer among the rules a poll gets.
    await _evaluate(host_id, group_id, [], route_count=150)
    [alert] = await _alerts(host_id)
    assert alert["acknowledged_by"] == db_module.RULE_REMOVED_RESOLVED_BY and alert["cleared_at"]


async def test_resolve_rule_alerts_closes_open_and_held_alerts():
    group_id, host_id = await _host()
    rule = await _rule()
    await _evaluate(host_id, group_id, [rule], route_count=150)
    [alert] = await _alerts(host_id)
    await db_module.acknowledge_monitoring_alert(alert["id"], "operator")
    assert await db_module.resolve_rule_alerts(rule["id"]) == 0
    [held] = await _alerts(host_id)
    assert held["acknowledged_by"] == "operator" and held["cleared_at"] and held["still_active"] == 0


async def test_a_rule_escalates_after_its_own_wait(monkeypatch):
    group_id, host_id = await _host()
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_after_minutes", 30)
    quick = await _rule(name="quick", escalate_after_minutes=5, escalate_to="critical")
    slow = await _rule(name="slow", metric="cpu", value=50.0, escalate_after_minutes=60)
    await _evaluate(host_id, group_id, [quick, slow], route_count=150, cpu_percent=60.0)
    alerts = {a["rule_id"]: a for a in await _alerts(host_id)}
    await _sql("UPDATE monitoring_alerts SET created_at = datetime('now', '-10 minutes')")

    # 10 minutes: past the quick rule's wait, not the global or the slow rule's.
    assert await _run_alert_escalation() == 1
    escalated = {a["rule_id"]: a for a in await _alerts(host_id)}
    assert escalated[quick["id"]]["severity"] == "critical"
    assert escalated[slow["id"]]["escalated"] == 0

    # 40 minutes: past the global wait, still not the slow rule's 60.
    await _sql(
        "UPDATE monitoring_alerts SET created_at = datetime('now', '-40 minutes') WHERE id = ?",
        (alerts[slow["id"]]["id"],),
    )
    assert await _run_alert_escalation() == 0


async def test_rule_settings_are_validated():
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        monitoring._validate_alert_rule_fields({"consecutive": 0})
    with pytest.raises(HTTPException):
        monitoring._validate_alert_rule_fields({"cooldown_minutes": -1})
    assert monitoring._validate_alert_rule_fields({"cooldown_minutes": 0})["cooldown_minutes"] == 0


# ── events ───────────────────────────────────────────────────────────────────


async def test_route_churn_resolves_an_hour_after_the_last_change():
    _, host_id = await _host()
    alert_id = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type=monitoring.ROUTE_CHURN_ALERT_TYPE,
        metric=monitoring.ROUTE_CHURN_METRIC,
        message="Route table changed",
        dedup_key=f"{host_id}:route_churn:churn",
        hold_acknowledged=True,
    )
    await _resolve_expired_poll_events()
    assert (await _alerts(host_id))[0]["acknowledged"] == 0
    await _sql("UPDATE monitoring_alerts SET last_seen_at = datetime('now', '-61 minutes') WHERE id = ?", (alert_id,))
    await _resolve_expired_poll_events()
    [alert] = await _alerts(host_id)
    assert alert["acknowledged"] == 1 and alert["cleared_at"]


# ── SLA ──────────────────────────────────────────────────────────────────────


async def test_an_sla_target_met_again_resolves_its_alert():
    _, host_id = await _host()
    recent = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    await _sql(
        "INSERT INTO monitoring_polls (host_id, poll_status, response_time_ms, packet_loss_pct, polled_at) "
        "VALUES (?, 'ok', 5.0, 0.0, ?)",
        (host_id, recent),
    )
    target = await db_module.create_sla_target("Edge latency", "latency", 10.0, 100.0, host_id=host_id)
    await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="sla_breach",
        metric="sla_latency",
        message="latency above target",
        dedup_key=f"sla:{target}:{host_id}",
    )
    result = await evaluate_sla_targets()
    assert result["met"] == 1
    [alert] = await _alerts(host_id)
    assert alert["acknowledged_by"] == "auto-resolved (target met)"


async def test_a_topology_sla_target_met_again_resolves_its_alert(monkeypatch):
    from netcontrol.routes import topology_sla

    _, host_id = await _host()
    target = {
        "id": 7001,
        "enabled": 1,
        "provider": "meraki",
        "org_ref": 5,
        "metric": "latency",
        "target_value": 10.0,
        "warning_value": 100.0,
        "window_days": 7,
    }
    entities = [
        {"provider": "meraki", "org_ref": 5, "entity_type": "uplink", "entity_id": eid, "name": eid, "host_id": host_id}
        for eid in ("uplink-met", "uplink-no-data")
    ]

    async def _entities(_target):
        return entities

    async def _values(_days, now=None):
        return {
            "window_start": "2026-01-01 00:00:00",
            "window_end": "2026-01-08 00:00:00",
            "entities": {("meraki", 5, "uplink", "uplink-met"): {"avg_latency_ms": 4.0, "latency_samples": 12}},
        }

    async def _record(results, _at):
        return [dict(r, previous_status="breach") for r in results]

    monkeypatch.setattr(topology_sla, "_entities", _entities)
    monkeypatch.setattr(db_module, "get_topology_entity_metric_values", _values)
    monkeypatch.setattr(db_module, "record_topology_sla_target_statuses", _record)
    keys = {}
    for eid in ("uplink-met", "uplink-no-data"):
        keys[eid] = f"sla:topo:7001:meraki:5:uplink:{eid}"
        await db_module.create_monitoring_alert(
            host_id=host_id,
            poll_id=None,
            alert_type="sla_breach",
            metric="sla_latency",
            message="latency above target",
            dedup_key=keys[eid],
        )

    result = await topology_sla.evaluate_topology_sla_targets([target])
    assert (result["met"], result["no_data"], result["resolved"]) == (1, 1, 1)
    by_key = {a["dedup_key"]: a for a in await _alerts(host_id)}
    assert by_key[keys["uplink-met"]]["acknowledged_by"] == monitoring.SLA_MET_RESOLVED_BY
    assert by_key[keys["uplink-met"]]["cleared_at"]
    assert by_key[keys["uplink-no-data"]]["acknowledged"] == 0


# ── baseline deviation ───────────────────────────────────────────────────────


@pytest.fixture
def baseline(monkeypatch):
    """One baseline rule on cpu_percent (cooldown 30 minutes) and a
    baseline of 50 ± 5 for every hour; ``set(None)`` takes it away."""
    from netcontrol.routes import baseline_alerting

    found: dict = {"row": {"baseline_avg": 50.0, "baseline_stddev": 5.0, "sample_count": 100}}
    rule = {
        "id": 1,
        "host_id": None,
        "group_id": None,
        "metric_name": "cpu_percent",
        "sensitivity": 2.0,
        "severity": "warning",
        "cooldown_minutes": 30,
    }

    async def _rules(enabled_only=False):
        return [rule]

    async def _baseline(*_args, **_kwargs):
        return found["row"]

    monkeypatch.setattr(db_module, "list_baseline_alert_rules", _rules)
    monkeypatch.setattr(db_module, "get_metric_baseline", _baseline)

    async def _poll_value(host_id: int, value: float) -> int:
        poll_id = await db_module.create_monitoring_poll(host_id)
        return await baseline_alerting.evaluate_baseline_alerts_for_poll(
            {"host_id": host_id, "cpu_percent": value}, poll_id
        )

    found["poll"] = _poll_value
    found["module"] = baseline_alerting
    return found


async def test_a_baseline_alert_resolves_back_in_band_not_without_a_baseline(baseline):
    _, host_id = await _host()
    assert await baseline["poll"](host_id, 90.0) == 1
    [alert] = await _alerts(host_id)
    assert alert["alert_type"] == "baseline_deviation" and alert["acknowledged"] == 0

    # No baseline for the hour: nothing can be said, the alert stays.
    saved, baseline["row"] = baseline["row"], None
    assert await baseline["poll"](host_id, 52.0) == 0
    assert (await _alerts(host_id))[0]["acknowledged"] == 0

    # Back in its band: resolved.
    baseline["row"] = saved
    assert await baseline["poll"](host_id, 52.0) == 0
    [alert] = await _alerts(host_id)
    assert alert["acknowledged_by"] == baseline["module"].BACK_IN_BAND_RESOLVED_BY and alert["cleared_at"]


async def test_a_baseline_alert_uses_the_rule_cooldown_and_holds_when_acknowledged(baseline, _quiet):
    _, host_id = await _host()
    await baseline["poll"](host_id, 90.0)
    await baseline["poll"](host_id, 52.0)
    # Out of band again within the rule's 30 minutes: the same alert reopens.
    await baseline["poll"](host_id, 90.0)
    [alert] = await _alerts(host_id)
    assert alert["acknowledged"] == 0 and alert["occurrence_count"] == 2
    assert len([s for s in _quiet if s.get("alert_type") == "baseline_deviation"]) == 1

    # Acknowledged while still out of band: held, no new alert.
    await db_module.acknowledge_monitoring_alert(alert["id"], "operator")
    await baseline["poll"](host_id, 90.0)
    [held] = await _alerts(host_id)
    assert held["acknowledged_by"] == "operator" and held["auto_clear"] == 1


# ── one resolve statement ────────────────────────────────────────────────────


async def test_security_event_alerts_resolve_by_prefix_with_the_one_statement():
    _, host_id = await _host()
    ids = {}
    for key in ("ids:opnsense:1:a", "ids:opnsense:1:b", "ids:opnsense:2:a"):
        ids[key] = await db_module.create_monitoring_alert(
            host_id=host_id, poll_id=None, alert_type="security_event", metric="ids", message="m", dedup_key=key
        )
    await db_module.acknowledge_monitoring_alert(ids["ids:opnsense:1:b"], "operator")
    assert await db_module.resolve_security_event_alerts("security_event", "ids:opnsense:1:", "muted") == 1
    by_key = {a["dedup_key"]: a for a in await _alerts(host_id)}
    assert by_key["ids:opnsense:1:a"]["acknowledged_by"] == "muted" and by_key["ids:opnsense:1:a"]["cleared_at"]
    assert by_key["ids:opnsense:1:b"]["acknowledged_by"] == "operator" and by_key["ids:opnsense:1:b"]["cleared_at"]
    assert by_key["ids:opnsense:2:a"]["acknowledged"] == 0
    assert await db_module.resolve_security_event_alerts("security_event", "", "muted") == 0


# ── migration ────────────────────────────────────────────────────────────────


async def test_migration_0150_backfills_cleared_at():
    _, host_id = await _host()
    alert_id = await db_module.create_monitoring_alert(
        host_id=host_id, poll_id=None, alert_type="threshold", metric="cpu", message="m"
    )
    await db_module.acknowledge_monitoring_alert(alert_id, "operator")
    await _sql("UPDATE monitoring_alerts SET cleared_at = NULL")
    migration = importlib.import_module("routes.migrations.0150_alert_cleared_at")
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    [alert] = await _alerts(host_id)
    assert alert["cleared_at"] == alert["acknowledged_at"] and alert["still_active"] == 0
