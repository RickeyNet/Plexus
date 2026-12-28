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
                 hold as the poll alerts; a rule off, deleted or moved
                 resolves what no other rule covers
* one resolve  - the security event alerts resolve with the same statement
* conditions   - two levels, a reset level, held for minutes (stored),
                 no data, rate of change, the Test replay
* compound     - AND / OR groups over other metrics, an unread metric
                 decides nothing; scope by site, tag and device type; an
                 active schedule (weekdays, hours, time zone)
* states       - open, acknowledged and resolved are distinct: a source
                 resolve, an operator's resolve, an acknowledgement that
                 expires, owner and notes, the state and owner filters
* migration    - 0150 backfills cleared_at; 0202 keeps old rules; 0203 too;
                 0205 gives today's rows their state
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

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


async def _allow_rule_change(_request, rule, _changes, **_kwargs):
    return rule


async def _host() -> tuple[int, int]:
    await db_module.init_db()
    # Takes the first group id, so a test that swaps the two returned ids fails.
    await db_module.create_group("unused")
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
    assert alert["state"] == "open" and alert["resolved_at"] is None and alert["resolved_by"] == ""
    assert len(_quiet) == 1

    # Cleared longer ago than the cooldown: a new alert.
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    await _sql("UPDATE monitoring_alerts SET cleared_at = datetime('now', '-20 minutes') WHERE id = ?", (alert["id"],))
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    assert len(await _alerts(host_id)) == 2 and len(_quiet) == 2


async def test_a_reopened_alert_keeps_each_clear_and_return_for_the_chart_marks(monkeypatch, _quiet):
    group_id, host_id = await _host()
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 15)
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    [alert] = await _alerts(host_id)
    window = (datetime.now(UTC) - timedelta(days=1), datetime.now(UTC) + timedelta(days=1))

    # Raised, cleared, raised again: two spells, the first closed, the second open.
    spells = await db_module.get_host_alert_marks(host_id, *window)
    assert len(spells) == 2 and {s["id"] for s in spells} == {alert["id"]}
    open_spell = next(s for s in spells if s["cleared_at"] is None)
    closed = next(s for s in spells if s["cleared_at"] is not None)
    assert closed["created_at"] == alert["created_at"]
    assert open_spell["created_at"] != alert["created_at"] or open_spell["created_at"] >= closed["cleared_at"]

    # Cleared once more: the second spell ends with the row's own clear.
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    spells = await db_module.get_host_alert_marks(host_id, *window)
    assert len(spells) == 2 and all(s["cleared_at"] is not None for s in spells)


async def test_an_alert_never_reopened_is_one_spell(_quiet):
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    window = (datetime.now(UTC) - timedelta(days=1), datetime.now(UTC) + timedelta(days=1))
    [spell] = await db_module.get_host_alert_marks(host_id, *window)
    assert spell["cleared_at"] is None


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


@pytest.mark.parametrize(
    ("metric", "operator", "value", "unread"),
    [
        ("route_count", "<", 10.0, {"poll_status": "error", "route_count": 0}),
        ("route_count", "<", 10.0, {"route_count": 0, "routes_read": False}),
        ("vpn_down", "==", 0.0, {"vpn_tunnels_down": 0, "vpn_read": False}),
        ("interface_down", "<", 1.0, {"if_down_count": 0, "if_details": []}),
        ("if_up", "<", 1.0, {"if_up_count": 0, "if_details": []}),
        ("uptime", "<", 300.0, {"uptime_seconds": None}),
    ],
)
async def test_a_rule_fires_only_on_a_value_the_poll_read(metric, operator, value, unread):
    group_id, host_id = await _host()
    rule = await _rule(metric=metric, operator=operator, value=value, cooldown_minutes=0)
    # The 0 a poll gives for a value it did not read raises nothing.
    await _evaluate(host_id, group_id, [rule], **unread)
    assert await _alerts(host_id) == []
    # The same value read does.
    read = {k: v for k, v in unread.items() if k not in ("poll_status", "routes_read", "vpn_read", "if_details")}
    read = {k: (0 if v is None else v) for k, v in read.items()}
    await _evaluate(host_id, group_id, [rule], **read)
    [alert] = await _alerts(host_id)
    assert alert["rule_id"] == rule["id"]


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


# ── levels, reset, duration, no data, rate of change ─────────────────────────


async def _rule_alerts(host_id: int) -> list[dict]:
    """The host's alerts raised by rules (not the built-in CPU check)."""
    return [a for a in await _alerts(host_id) if a["rule_id"]]


def _at(minutes: float) -> str:
    """A poll's read time, ``minutes`` after a fixed start."""
    return (datetime(2026, 1, 5, 8, 0, tzinfo=UTC) + timedelta(minutes=minutes)).isoformat()


async def test_a_rule_with_two_levels_raises_warning_then_escalates_to_critical(_quiet):
    group_id, host_id = await _host()
    rule = await _rule(metric="cpu", value=80.0, critical_value=95.0, cooldown_minutes=0)
    await _evaluate(host_id, group_id, [rule], cpu_percent=85.0)
    [alert] = await _rule_alerts(host_id)
    assert alert["severity"] == "warning" and alert["threshold"] == 80.0
    await _evaluate(host_id, group_id, [rule], cpu_percent=97.0)
    [alert] = await _rule_alerts(host_id)
    assert alert["severity"] == "critical" and alert["escalated"] == 1
    escalated = [n for n in _quiet if n.get("event") == "escalated"]
    assert [n["alert_id"] for n in escalated] == [alert["id"]]
    # Again at critical: no second escalation.
    await _evaluate(host_id, group_id, [rule], cpu_percent=98.0)
    assert (await _rule_alerts(host_id))[0]["escalation_count"] == 1


async def test_a_rule_past_its_critical_level_opens_at_critical():
    group_id, host_id = await _host()
    rule = await _rule(metric="cpu", value=80.0, critical_value=95.0, cooldown_minutes=0)
    await _evaluate(host_id, group_id, [rule], cpu_percent=99.0)
    [alert] = await _rule_alerts(host_id)
    assert alert["severity"] == "critical" and alert["threshold"] == 95.0 and alert["escalated"] == 0


async def test_a_reset_level_keeps_the_alert_open_until_the_value_is_back_past_it():
    group_id, host_id = await _host()
    rule = await _rule(metric="cpu", value=90.0, reset_value=70.0, cooldown_minutes=0)
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0)
    # Below the trigger, above the reset: still open.
    await _evaluate(host_id, group_id, [rule], cpu_percent=80.0)
    [alert] = await _rule_alerts(host_id)
    assert alert["acknowledged"] == 0
    # At the reset level: resolved.
    await _evaluate(host_id, group_id, [rule], cpu_percent=70.0)
    [alert] = await _rule_alerts(host_id)
    assert alert["acknowledged_by"] == "auto-resolved"
    # Between the levels with no alert open: nothing is raised.
    await _evaluate(host_id, group_id, [rule], cpu_percent=80.0)
    assert len(await _rule_alerts(host_id)) == 1


async def test_a_held_for_condition_fires_after_its_minutes_and_survives_a_restart(monkeypatch):
    group_id, host_id = await _host()
    rule = await _rule(metric="cpu", value=90.0, duration_minutes=10, cooldown_minutes=0)
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, read_at=_at(0))
    assert await db_module.get_alert_rule_holds(host_id) != {}
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, read_at=_at(5))
    assert await _rule_alerts(host_id) == []
    # A restart: the in-memory state is gone, the stored start is not.
    monkeypatch.setattr(monitoring, "_RULE_STREAKS", {})
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, read_at=_at(10))
    [alert] = await _rule_alerts(host_id)
    assert alert["rule_id"] == rule["id"]
    # The condition clears: the stored start goes, and the alert resolves.
    await _evaluate(host_id, group_id, [rule], cpu_percent=50.0, read_at=_at(15))
    assert await db_module.get_alert_rule_holds(host_id) == {}
    assert (await _rule_alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


async def test_a_rule_no_longer_applying_drops_its_stored_hold():
    group_id, host_id = await _host()
    rule = await _rule(metric="cpu", value=90.0, duration_minutes=10)
    other = await _rule(name="other", metric="memory", value=99.0, duration_minutes=5)
    await _evaluate(host_id, group_id, [rule, other], cpu_percent=95.0, read_at=_at(0))
    assert set(await db_module.get_alert_rule_holds(host_id)) == {rule["id"]}
    await _evaluate(host_id, group_id, [other], cpu_percent=95.0, read_at=_at(1))
    assert await db_module.get_alert_rule_holds(host_id) == {}


async def test_a_no_data_rule_fires_when_the_value_is_not_read_and_resolves_when_it_is():
    group_id, host_id = await _host()
    rule = await _rule(metric="cpu", rule_type="no_data", consecutive=2, cooldown_minutes=0)
    await _evaluate(host_id, group_id, [rule], cpu_percent=None)
    assert await _rule_alerts(host_id) == []
    await _evaluate(host_id, group_id, [rule], poll_status="error")
    [alert] = await _rule_alerts(host_id)
    assert alert["alert_type"] == "no_data" and alert["value"] is None and "no cpu value" in alert["message"]
    await _evaluate(host_id, group_id, [rule], cpu_percent=12.0)
    assert (await _rule_alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


async def test_a_rate_of_change_rule_judges_the_change_per_minute():
    group_id, host_id = await _host()
    rule = await _rule(rule_type="rate_of_change", metric="route_count", operator="<=", value=-10.0, cooldown_minutes=0)
    # The first read has nothing to compare with.
    await _evaluate(host_id, group_id, [rule], route_count=500, read_at=_at(0))
    # 500 -> 480 in 5 minutes: -4 a minute.
    await _evaluate(host_id, group_id, [rule], route_count=480, read_at=_at(5))
    assert await _rule_alerts(host_id) == []
    # 480 -> 300 in 5 minutes: -36 a minute.
    await _evaluate(host_id, group_id, [rule], route_count=300, read_at=_at(10))
    [alert] = await _rule_alerts(host_id)
    assert alert["alert_type"] == "rate_of_change" and alert["value"] == -36.0
    # Steady again: resolved.
    await _evaluate(host_id, group_id, [rule], route_count=300, read_at=_at(15))
    assert (await _rule_alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


@pytest.mark.parametrize(
    "fields",
    [
        {"rule_type": "sometimes"},
        {"duration_minutes": -1},
        {"critical_value": "high"},
    ],
)
async def test_rule_condition_fields_are_validated(fields):
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        monitoring._validate_alert_rule_fields(fields)


@pytest.mark.parametrize(
    "rule",
    [
        {"operator": ">=", "value": 80, "critical_value": 70},
        {"operator": "<", "value": 10, "critical_value": 20},
        {"operator": ">=", "value": 80, "reset_value": 90},
        {"operator": "==", "value": 1, "reset_value": 0},
        {"operator": ">=", "value": 80, "critical_value": 90, "severity": "critical"},
        {"rule_type": "no_data", "critical_value": 1},
        {"metric": "if_utilization_pct", "operator": ">=", "value": 80, "duration_minutes": 5},
    ],
)
async def test_rule_levels_that_do_not_fit_are_refused(rule):
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        monitoring._check_rule_conditions({"metric": "cpu", "severity": "warning", **rule})


def test_replay_reports_when_a_rule_would_have_fired():
    from netcontrol import alert_rule_conditions as cond

    start = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
    values = [50, 85, 85, 97, 60, 85, 50]
    points = [(start + timedelta(minutes=5 * i), float(v)) for i, v in enumerate(values)]
    rule = {"operator": ">=", "value": 80, "critical_value": 95, "consecutive": 2, "severity": "warning"}
    result = cond.replay(rule, points)
    assert result.points == 7
    [first] = result.firings  # the single 85 at 25 minutes is one poll: not two in a row
    assert first.started_at == points[2][0] and first.ended_at == points[4][0]
    assert first.severity == "critical" and first.peak == 97.0


def test_replay_of_a_no_data_rule_fills_the_gaps_of_the_history():
    from netcontrol import alert_rule_conditions as cond

    start = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
    samples = [(start + timedelta(minutes=m), 1.0) for m in (5, 10, 40, 45)]
    points = cond.fill_gaps(samples, 300, start, start + timedelta(minutes=50))
    assert [v for _t, v in points].count(None) == 5
    result = cond.replay({"rule_type": "no_data", "duration_minutes": 10}, points)
    [gap] = result.firings
    assert gap.started_at == start + timedelta(minutes=25) and gap.ended_at == start + timedelta(minutes=40)


# ── compound conditions, wider scope, schedule ───────────────────────────────


def _groups(match: str, *groups: tuple[str, list[tuple[str, str, float]]]) -> dict:
    return {
        "match": match,
        "groups": [
            {"match": g_match, "conditions": [{"metric": m, "operator": o, "value": v} for m, o, v in items]}
            for g_match, items in groups
        ],
    }


async def _compound_rule(conditions: dict, **fields) -> dict:
    import json

    return await _rule(metric="cpu", value=80.0, cooldown_minutes=0, conditions=json.dumps(conditions), **fields)


async def test_an_and_rule_fires_only_when_every_part_holds():
    group_id, host_id = await _host()
    rule = await _compound_rule(_groups("all", ("all", [("memory", ">=", 90.0)])))
    assert rule["conditions"]["groups"][0]["conditions"][0]["metric"] == "memory"
    await _evaluate(host_id, group_id, [rule], cpu_percent=85.0, memory_percent=50.0)
    assert await _rule_alerts(host_id) == []
    await _evaluate(host_id, group_id, [rule], cpu_percent=85.0, memory_percent=95.0)
    [alert] = await _rule_alerts(host_id)
    assert alert["value"] == 85.0 and alert["message"].endswith("; with memory = 95.0")
    # One part gone: resolved.
    await _evaluate(host_id, group_id, [rule], cpu_percent=85.0, memory_percent=50.0)
    assert (await _rule_alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


async def test_an_or_rule_fires_on_any_part_and_groups_join_their_own_way():
    group_id, host_id = await _host()
    # cpu >= 80 OR (memory >= 90 AND routes < 5)
    rule = await _compound_rule(_groups("any", ("all", [("memory", ">=", 90.0), ("route_count", "<", 5.0)])))
    await _evaluate(host_id, group_id, [rule], cpu_percent=10.0, memory_percent=95.0, route_count=10)
    assert await _rule_alerts(host_id) == []
    await _evaluate(host_id, group_id, [rule], cpu_percent=10.0, memory_percent=95.0, route_count=2)
    [alert] = await _rule_alerts(host_id)
    assert alert["severity"] == "warning" and alert["value"] == 10.0


async def test_a_compound_part_the_poll_did_not_read_decides_nothing():
    group_id, host_id = await _host()
    rule = await _compound_rule(_groups("all", ("all", [("route_count", "<", 5.0)])))
    # Routes not read: unknown, nothing raised.
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, route_count=0, routes_read=False)
    assert await _rule_alerts(host_id) == []
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, route_count=2)
    assert len(await _rule_alerts(host_id)) == 1
    # Not read again: the open alert is not resolved.
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, route_count=0, routes_read=False)
    assert (await _rule_alerts(host_id))[0]["acknowledged"] == 0
    # A false part decides even with another unknown: an AND is false.
    await _evaluate(host_id, group_id, [rule], cpu_percent=50.0, route_count=0, routes_read=False)
    assert (await _rule_alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


async def test_a_rule_scoped_by_site_tag_and_device_type_covers_only_those_hosts():
    group_id, host_id = await _host()
    other_id = await db_module.add_host(group_id, "edge-2", "192.0.2.11", device_type="arista_eos")
    site = await db_module.create_geo_site("Site Alpha")
    tag = await db_module.create_tag(name="core")
    await _sql("UPDATE hosts SET site_id = ? WHERE id IN (?, ?)", (site["id"], host_id, other_id))
    await db_module.set_object_data("host", str(host_id), [tag["id"]], {})
    await db_module.set_object_data("host", str(other_id), [tag["id"]], {})
    await _rule(
        metric="cpu", value=80.0, cooldown_minutes=0, site_id=site["id"], tag_id=tag["id"], device_type="cisco_ios"
    )
    [rule] = await db_module.get_alert_rules(enabled_only=True)
    assert rule["scope_host_ids"] == {host_id}
    assert (rule["site_name"], rule["tag_name"]) == ("Site Alpha", "core")
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0)
    await _evaluate(other_id, group_id, [rule], cpu_percent=95.0)
    assert len(await _rule_alerts(host_id)) == 1 and await _rule_alerts(other_id) == []
    # The listing for the API carries no host sets.
    assert "scope_host_ids" not in (await db_module.get_alert_rules())[0]
    # A tag taken off: the rule no longer covers the host, and its alert resolves.
    await db_module.set_object_data("host", str(host_id), [], {})
    [rule] = await db_module.get_alert_rules(enabled_only=True)
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0)
    assert (await _rule_alerts(host_id))[0]["acknowledged_by"] == db_module.RULE_REMOVED_RESOLVED_BY


async def test_a_rule_outside_its_schedule_raises_nothing_and_leaves_its_alert_open():
    group_id, host_id = await _host()
    # Mondays 09:00 to 17:00 UTC; _at(0) is Monday 2026-01-05 08:00.
    rule = await _rule(
        metric="cpu", value=80.0, cooldown_minutes=0, schedule_days=1, schedule_start="09:00", schedule_end="17:00"
    )
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, read_at=_at(0))
    assert await _rule_alerts(host_id) == []
    await _evaluate(host_id, group_id, [rule], cpu_percent=95.0, read_at=_at(60))
    assert len(await _rule_alerts(host_id)) == 1
    # Past 17:00 the value is fine, but the rule is paused: still open.
    await _evaluate(host_id, group_id, [rule], cpu_percent=10.0, read_at=_at(10 * 60))
    assert (await _rule_alerts(host_id))[0]["acknowledged"] == 0
    # Next Monday in hours: judged, resolved.
    await _evaluate(host_id, group_id, [rule], cpu_percent=10.0, read_at=_at(7 * 24 * 60 + 90))
    assert (await _rule_alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"


def test_a_schedule_across_midnight_belongs_to_the_day_it_starts():
    from netcontrol import alert_rule_conditions as cond

    # Mondays 22:00 to 06:00.
    rule = {"schedule_days": 1, "schedule_start": "22:00", "schedule_end": "06:00"}
    monday = datetime(2026, 1, 5, tzinfo=UTC)
    assert cond.schedule_active(rule, monday + timedelta(hours=23))
    assert cond.schedule_active(rule, monday + timedelta(days=1, hours=3))  # Tuesday 03:00
    assert not cond.schedule_active(rule, monday + timedelta(hours=3))  # Monday 03:00: Sunday's band
    assert not cond.schedule_active(rule, monday + timedelta(hours=12))
    # In a time zone: 09:00 to 17:00 New York is 14:00 to 22:00 UTC in January.
    ny = {"schedule_start": "09:00", "schedule_end": "17:00", "schedule_time_zone": "America/New_York"}
    assert cond.schedule_active(ny, monday + timedelta(hours=15))
    assert not cond.schedule_active(ny, monday + timedelta(hours=10))
    # No schedule: always.
    assert cond.schedule_active({}, monday)


@pytest.mark.parametrize(
    ("days", "start", "end", "zone"),
    [
        (128, "", "", ""),
        (0, "09:00", "", ""),
        (0, "25:00", "26:00", ""),
        (0, "09:00", "09:00", ""),
        (0, "", "", "Mars/Base"),
    ],
)
def test_a_bad_schedule_is_refused(days, start, end, zone):
    from netcontrol import alert_rule_conditions as cond

    with pytest.raises(ValueError):
        cond.normalize_schedule(days, start, end, zone)


def test_every_weekday_is_stored_as_no_restriction():
    from netcontrol import alert_rule_conditions as cond

    stored = cond.normalize_schedule(127, "9:00", "17:30", "")
    assert (stored["schedule_days"], stored["schedule_start"]) == (0, "09:00")


_ONE = {"metric": "memory", "operator": ">", "value": 1}


@pytest.mark.parametrize(
    "conditions",
    [
        "not json",
        {"match": "most", "groups": [{"match": "all", "conditions": [_ONE]}]},
        {"groups": [{"match": "all", "conditions": []}]},
        {"groups": [{"conditions": [{**_ONE, "metric": "nonsense"}]}]},
        {"groups": [{"conditions": [{**_ONE, "metric": "if_utilization_pct"}]}]},
        {"groups": [{"conditions": [{**_ONE, "operator": "~"}]}]},
        {"groups": [{"conditions": [{**_ONE, "value": "high"}]}]},
        {"groups": [{"conditions": [_ONE]}] * 6},
    ],
)
async def test_bad_compound_conditions_are_refused(conditions):
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        monitoring._validate_alert_rule_fields({"conditions": conditions})


@pytest.mark.parametrize(
    "rule",
    [
        {"rule_type": "no_data"},
        {"operator": ">=", "value": 80, "reset_value": 70},
        {"metric": "if_utilization_pct", "operator": ">=", "value": 80},
    ],
)
async def test_compound_conditions_that_do_not_fit_the_rule_are_refused(rule):
    from fastapi import HTTPException

    conditions = _groups("all", ("all", [("memory", ">=", 90.0)]))
    with pytest.raises(HTTPException):
        monitoring._check_rule_conditions({"metric": "cpu", "severity": "warning", "conditions": conditions, **rule})


def test_replay_of_a_compound_rule_reads_the_other_metric_at_each_poll():
    from netcontrol import alert_rule_conditions as cond

    start = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
    cpu = [(start + timedelta(minutes=5 * i), 90.0) for i in range(6)]
    memory = {
        "memory": [(start + timedelta(minutes=5 * i, seconds=-10), v) for i, v in enumerate([50, 50, 95, 95, 50, 50])]
    }
    rule = {"operator": ">=", "value": 80, "conditions": _groups("all", ("all", [("memory", ">=", 90.0)]))}
    result = cond.replay(rule, cpu, lambda at: cond.values_at(memory, at, timedelta(minutes=7)))
    [firing] = result.firings
    assert firing.started_at == cpu[2][0] and firing.ended_at == cpu[4][0]
    # A stored value older than the age limit is not read.
    assert cond.values_at(memory, start + timedelta(hours=2), timedelta(minutes=7)) == {"memory": None}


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


async def test_migration_0202_keeps_existing_rules_as_they_were():
    group_id, host_id = await _host()
    await _sql(
        "ALTER TABLE alert_rules DROP COLUMN critical_value, DROP COLUMN reset_value, DROP COLUMN duration_minutes"
    )
    await _sql("DROP TABLE alert_rule_holds")
    await _sql(
        "INSERT INTO alert_rules (name, metric, operator, value, cooldown_minutes) VALUES ('old', 'cpu', '>=', 80, 0)"
    )
    migration = importlib.import_module("routes.migrations.0202_alert_rule_levels_and_holds")
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    [rule] = await db_module.get_alert_rules()
    assert rule["rule_type"] == "threshold" and rule["critical_value"] is None
    assert rule["reset_value"] is None and rule["duration_minutes"] == 0
    # It fires and resolves as before.
    await _evaluate(host_id, group_id, [rule], cpu_percent=85.0)
    [alert] = await _alerts(host_id)
    assert alert["severity"] == "warning" and alert["message"] == "Rule 'old': cpu = 85.0 >= 80.0"
    await _evaluate(host_id, group_id, [rule], cpu_percent=79.0)
    assert (await _alerts(host_id))[0]["acknowledged_by"] == "auto-resolved"
    assert await db_module.get_alert_rule_holds(host_id) == {}


async def test_migration_0203_keeps_existing_rules_as_they_were():
    group_id, host_id = await _host()
    await _sql(
        "ALTER TABLE alert_rules DROP COLUMN conditions, DROP COLUMN site_id, DROP COLUMN tag_id,"
        " DROP COLUMN device_type, DROP COLUMN schedule_days, DROP COLUMN schedule_start,"
        " DROP COLUMN schedule_end, DROP COLUMN schedule_time_zone"
    )
    await _sql(
        "INSERT INTO alert_rules (name, metric, operator, value, cooldown_minutes) VALUES ('old', 'cpu', '>=', 80, 0)"
    )
    migration = importlib.import_module("routes.migrations.0203_alert_rule_compound_scope_schedule")
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    [rule] = await db_module.get_alert_rules(enabled_only=True)
    assert rule["conditions"] is None and rule["site_id"] is None and rule["tag_id"] is None
    assert (rule["device_type"], rule["schedule_days"], rule["schedule_start"]) == ("", 0, "")
    assert "scope_host_ids" not in rule
    await _evaluate(host_id, group_id, [rule], cpu_percent=85.0)
    [alert] = await _alerts(host_id)
    assert alert["message"] == "Rule 'old': cpu = 85.0 >= 80.0"


# ── states ───────────────────────────────────────────────────────────────────


async def test_open_acknowledged_and_resolved_are_distinct_states(_quiet):
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    [alert] = await _alerts(host_id)
    assert alert["state"] == "open" and alert["acknowledged"] == 0

    assert await db_module.acknowledge_monitoring_alert(alert["id"], "operator")
    [acked] = await _alerts(host_id)
    assert acked["state"] == "acknowledged" and acked["acknowledged"] == 1 and acked["resolved_at"] is None

    # Still high: held, still acknowledged.
    await _evaluate(host_id, group_id, cpu_percent=96.0)
    [held] = await _alerts(host_id)
    assert held["state"] == "acknowledged" and held["still_active"] == 1

    # It clears: resolved by its source, the acknowledgement kept.
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    [resolved] = await _alerts(host_id)
    assert resolved["state"] == "resolved" and resolved["resolved_at"]
    assert resolved["resolved_by"] == "auto-resolved" and resolved["acknowledged_by"] == "operator"

    # A resolved alert cannot be acknowledged again.
    assert not await db_module.acknowledge_monitoring_alert(alert["id"], "someone")
    [still] = await _alerts(host_id)
    assert still["state"] == "resolved" and still["acknowledged_by"] == "operator"


async def test_an_open_alert_its_source_resolves_is_resolved_not_acknowledged(_quiet):
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    await _evaluate(host_id, group_id, cpu_percent=30.0)
    [alert] = await _alerts(host_id)
    assert alert["state"] == "resolved" and alert["resolved_by"] == "auto-resolved" and alert["resolved_at"]


async def test_an_operator_resolve_closes_the_alert_and_the_next_occurrence_is_new(_quiet):
    group_id, host_id = await _host()
    await _evaluate(host_id, group_id, cpu_percent=95.0)
    [alert] = await _alerts(host_id)
    assert await db_module.resolve_alerts_by_operator([alert["id"]], "operator") == 1
    [resolved] = await _alerts(host_id)
    assert resolved["state"] == "resolved" and resolved["resolved_by"] == "operator"
    assert resolved["acknowledged_by"] == "operator" and resolved["cleared_at"] and resolved["still_active"] == 0
    # Resolving it again changes nothing.
    assert await db_module.resolve_alerts_by_operator([alert["id"]], "other") == 0

    # Still high at the next poll: a new alert, notified.
    await _evaluate(host_id, group_id, cpu_percent=97.0)
    alerts = await _alerts(host_id)
    assert [a["state"] for a in alerts] == ["resolved", "open"] and len(_quiet) == 2


async def test_an_operator_resolve_keeps_to_the_hosts_it_may_change():
    group_id, host_id = await _host()
    other = await db_module.add_host(group_id, "edge-2", "192.0.2.11")
    mine = await db_module.create_monitoring_alert(host_id, None, "threshold", "cpu", "m", notify=False)
    theirs = await db_module.create_monitoring_alert(other, None, "threshold", "cpu", "m", notify=False)
    assert await db_module.resolve_alerts_by_operator([mine, theirs], "operator", host_ids=[host_id]) == 1
    assert (await db_module.get_monitoring_alert(theirs))["state"] == "open"


async def test_an_acknowledgement_that_expires_opens_the_alert_again():
    _, host_id = await _host()
    alert_id = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    await db_module.acknowledge_monitoring_alert(alert_id, "operator", expires_minutes=60)
    acked = await db_module.get_monitoring_alert(alert_id)
    assert acked["state"] == "acknowledged" and acked["ack_expires_at"]

    # Not yet run out: nothing changes.
    assert await db_module.expire_alert_acknowledgements() == 0
    await _sql("UPDATE monitoring_alerts SET ack_expires_at = datetime('now', '-1 minutes') WHERE id = ?", (alert_id,))
    assert await db_module.expire_alert_acknowledgements() == 1
    reopened = await db_module.get_monitoring_alert(alert_id)
    assert reopened["state"] == "open" and reopened["acknowledged"] == 0
    assert reopened["acknowledged_by"] == "" and reopened["ack_expires_at"] is None
    # The next occurrence counts on it.
    again = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    assert again == alert_id


async def test_an_acknowledgement_without_expiry_never_runs_out():
    _, host_id = await _host()
    alert_id = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    await db_module.acknowledge_monitoring_alert(alert_id, "operator", expires_minutes=60)
    await db_module.acknowledge_monitoring_alert(alert_id, "operator")  # again, with no expiry
    assert (await db_module.get_monitoring_alert(alert_id))["ack_expires_at"] is None
    assert await db_module.expire_alert_acknowledgements() == 0


async def test_an_expired_acknowledgement_of_a_key_already_open_is_resolved():
    _, host_id = await _host()
    first = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    await db_module.acknowledge_monitoring_alert(first, "operator", expires_minutes=5)
    second = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    assert second != first
    await _sql("UPDATE monitoring_alerts SET ack_expires_at = datetime('now', '-1 minutes') WHERE id = ?", (first,))
    assert await db_module.expire_alert_acknowledgements() == 0
    expired = await db_module.get_monitoring_alert(first)
    assert expired["state"] == "resolved" and expired["resolved_by"] == db_module.ACK_EXPIRED_RESOLVED_BY
    assert (await db_module.get_monitoring_alert(second))["state"] == "open"


async def test_two_expired_acknowledgements_of_one_key_open_only_the_newest():
    _, host_id = await _host()
    older = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    await db_module.acknowledge_monitoring_alert(older, "operator", expires_minutes=5)
    newer = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    await db_module.acknowledge_monitoring_alert(newer, "operator", expires_minutes=5)
    await _sql("UPDATE monitoring_alerts SET ack_expires_at = datetime('now', '-1 minutes')")
    assert await db_module.expire_alert_acknowledgements() == 1
    assert (await db_module.get_monitoring_alert(newer))["state"] == "open"
    assert (await db_module.get_monitoring_alert(older))["state"] == "resolved"


async def test_the_escalation_pass_opens_expired_acknowledgements_again(monkeypatch):
    _, host_id = await _host()
    alert_id = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    await db_module.acknowledge_monitoring_alert(alert_id, "operator", expires_minutes=5)
    await _sql("UPDATE monitoring_alerts SET ack_expires_at = datetime('now', '-1 minutes')")

    async def _claimed(*_args, **_kwargs) -> bool:
        return True

    monkeypatch.setattr(db_module, "claim_scheduled_run", _claimed)
    await monitoring._claimed_escalation_pass()
    assert (await db_module.get_monitoring_alert(alert_id))["state"] == "open"


async def test_alerts_filter_by_state_and_owner():
    _, host_id = await _host()
    ids = [
        await db_module.create_monitoring_alert(host_id, None, "trap", f"trap_{n}", "m", notify=False) for n in range(3)
    ]
    await db_module.acknowledge_monitoring_alert(ids[1], "operator")
    await db_module.resolve_alerts_by_operator([ids[2]], "operator")
    assert await db_module.set_alert_owner(ids[0], "night-shift")
    assert await db_module.set_alert_owner(ids[1], "night-shift")

    async def _ids(**filters) -> list[int]:
        return sorted(a["id"] for a in await db_module.get_monitoring_alerts(host_id=host_id, **filters))

    assert await _ids(state="open") == [ids[0]]
    assert await _ids(state="acknowledged") == [ids[1]]
    assert await _ids(state="resolved") == [ids[2]]
    assert await _ids(state="unresolved") == ids[:2]
    assert await _ids(owner="night-shift") == ids[:2]
    assert await _ids(owner="") == [ids[2]]
    assert await _ids(owner="night-shift", state="open") == [ids[0]]
    assert await db_module.count_monitoring_alerts(host_id=host_id, state="unresolved", owner="night-shift") == 2
    with pytest.raises(ValueError):
        await db_module.get_monitoring_alerts(state="snoozed")

    # Acknowledge-matching takes the owner filter too.
    other = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_z", "m", notify=False)
    assert (await db_module.acknowledge_matching_alerts("operator", host_id=host_id, owner="night-shift"))[0] == 1
    assert (await db_module.get_monitoring_alert(other))["state"] == "open"
    assert (await db_module.get_monitoring_alert(ids[0]))["state"] == "acknowledged"


async def test_bulk_acknowledge_sets_the_state_and_its_expiry():
    _, host_id = await _host()
    alert_id = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    assert await db_module.bulk_acknowledge_alerts([alert_id], "operator", expires_minutes=30) == 1
    alert = await db_module.get_monitoring_alert(alert_id)
    assert alert["state"] == "acknowledged" and alert["ack_expires_at"]


async def test_notes_are_kept_oldest_first_and_go_with_their_alert():
    _, host_id = await _host()
    alert_id = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_x", "m", notify=False)
    first = await db_module.add_alert_note(alert_id, "operator", "Looking at the uplink.")
    await db_module.add_alert_note(alert_id, "night-shift", "Carrier ticket opened.")
    assert first and first["author"] == "operator" and first["created_at"]
    notes = await db_module.list_alert_notes(alert_id)
    assert [n["body"] for n in notes] == ["Looking at the uplink.", "Carrier ticket opened."]
    assert await db_module.add_alert_note(999999, "operator", "nowhere") is None
    await _sql("DELETE FROM monitoring_alerts WHERE id = ?", (alert_id,))
    assert await db_module.list_alert_notes(alert_id) == []


async def test_migration_0205_gives_todays_rows_their_state():
    group_id, host_id = await _host()
    open_id = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_a", "m", notify=False)
    held_id = await db_module.create_monitoring_alert(host_id, None, "threshold", "cpu", "m", notify=False)
    acked_trap = await db_module.create_monitoring_alert(host_id, None, "trap", "trap_b", "m", notify=False)
    auto_id = await db_module.create_monitoring_alert(host_id, None, "threshold", "memory", "m", notify=False)
    cleared_id = await db_module.create_monitoring_alert(host_id, None, "threshold", "vpn", "m", notify=False)
    # Today's shapes, written as the code before the states wrote them.
    await _sql(
        """UPDATE monitoring_alerts SET acknowledged = 1, acknowledged_by = 'operator',
           acknowledged_at = datetime('now', '-5 minutes'), auto_clear = 1 WHERE id = ?""",
        (held_id,),
    )
    await _sql(
        """UPDATE monitoring_alerts SET acknowledged = 1, acknowledged_by = 'operator',
           acknowledged_at = datetime('now', '-5 minutes') WHERE id = ?""",
        (acked_trap,),
    )
    await _sql(
        """UPDATE monitoring_alerts SET acknowledged = 1, acknowledged_by = 'auto-resolved (stale)',
           acknowledged_at = datetime('now'), cleared_at = datetime('now'), auto_clear = 1 WHERE id = ?""",
        (auto_id,),
    )
    await _sql(
        """UPDATE monitoring_alerts SET acknowledged = 1, acknowledged_by = 'operator',
           acknowledged_at = datetime('now', '-9 minutes'), cleared_at = datetime('now', '-2 minutes'),
           auto_clear = 1 WHERE id = ?""",
        (cleared_id,),
    )
    await _sql("UPDATE monitoring_alerts SET state = 'open', resolved_at = NULL, resolved_by = ''")
    migration = importlib.import_module("routes.migrations.0205_alert_lifecycle")
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    rows = {a["id"]: a for a in await _alerts(host_id)}
    assert rows[open_id]["state"] == "open" and rows[open_id]["resolved_at"] is None
    assert rows[held_id]["state"] == "acknowledged" and rows[acked_trap]["state"] == "acknowledged"
    assert rows[auto_id]["state"] == "resolved" and rows[auto_id]["resolved_by"] == "auto-resolved (stale)"
    assert rows[auto_id]["resolved_at"] == rows[auto_id]["cleared_at"]
    assert rows[cleared_id]["state"] == "resolved" and rows[cleared_id]["resolved_by"] == "auto-resolved"
    assert rows[cleared_id]["resolved_at"] == rows[cleared_id]["cleared_at"]
    # Every row: open exactly when not acknowledged.
    assert all((a["state"] == "open") == (a["acknowledged"] == 0) for a in rows.values())


async def _baseline_alerts(**second_rule) -> tuple:
    """A group baseline rule on cpu_percent (and a second rule when fields are
    given) and one open deviation alert on a host of the group."""
    from netcontrol.routes import baseline_alerting

    group_id, host_id = await _host()
    rule_id = await db_module.create_baseline_alert_rule(name="first", metric_name="cpu_percent", group_id=group_id)
    other_id = None
    if second_rule:
        fields = {"name": "second", "metric_name": "cpu_percent", "host_id": host_id} | second_rule
        other_id = await db_module.create_baseline_alert_rule(**fields)
    await db_module.create_monitoring_alert(
        host_id,
        None,
        "baseline_deviation",
        "baseline_cpu_percent",
        "cpu high",
        dedup_key=baseline_alerting.baseline_alert_key(host_id, "cpu_percent"),
        hold_acknowledged=True,
    )
    return baseline_alerting, host_id, rule_id, other_id


async def _change_rule(module, rule_id: int, change: str) -> None:
    request = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
    if change == "delete":
        await module.delete_rule(rule_id, request)
    else:
        updates = {"off": {"enabled": False}, "metric": {"metric_name": "memory_percent"}}[change]
        await module.update_rule(rule_id, module.BaselineAlertRuleUpdate(**updates), request)


@pytest.mark.parametrize("change", ["off", "delete", "metric"])
async def test_a_baseline_rule_removed_resolves_its_alerts(monkeypatch, _quiet, change):
    module, host_id, rule_id, _ = await _baseline_alerts()
    monkeypatch.setattr(module, "require_rule_change", _allow_rule_change)
    await _change_rule(module, rule_id, change)
    (alert,) = await _alerts(host_id)
    assert alert["acknowledged_by"] == db_module.RULE_REMOVED_RESOLVED_BY and alert["cleared_at"]
    assert not [a for a in _quiet if a.get("event") == "resolved"]


@pytest.mark.parametrize("change", ["off", "delete"])
async def test_a_baseline_alert_another_rule_covers_stays_open(monkeypatch, change):
    module, host_id, rule_id, other_id = await _baseline_alerts(name="second")
    monkeypatch.setattr(module, "require_rule_change", _allow_rule_change)
    await _change_rule(module, rule_id, change)
    (alert,) = await _alerts(host_id)
    assert alert["acknowledged"] == 0 and not alert["cleared_at"]
    # The last rule covering the device goes: the alert resolves.
    await _change_rule(module, other_id, change)
    (alert,) = await _alerts(host_id)
    assert alert["acknowledged"] == 1 and alert["cleared_at"]


@pytest.mark.parametrize("second", [{"enabled": 0}, {"metric_name": "memory_percent"}])
async def test_a_rule_that_does_not_cover_keeps_no_baseline_alert_open(monkeypatch, second):
    module, host_id, rule_id, _ = await _baseline_alerts(**second)
    monkeypatch.setattr(module, "require_rule_change", _allow_rule_change)
    await _change_rule(module, rule_id, "off")
    (alert,) = await _alerts(host_id)
    assert alert["acknowledged"] == 1 and alert["cleared_at"]


async def test_a_baseline_rule_turned_off_during_a_poll_leaves_no_alert_open(baseline, monkeypatch):
    _, host_id = await _host()
    reads = iter([await db_module.list_baseline_alert_rules(enabled_only=True), []])

    async def _rules(**_kwargs):
        return next(reads)

    monkeypatch.setattr(db_module, "list_baseline_alert_rules", _rules)
    await baseline["poll"](host_id, 90.0)
    (alert,) = await _alerts(host_id)
    assert alert["acknowledged_by"] == db_module.RULE_REMOVED_RESOLVED_BY and alert["cleared_at"]


async def test_app_start_closes_a_baseline_alert_no_rule_covers(monkeypatch, request):
    from mcp_helpers import admin_client

    _, host_id = await _host()
    await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=await db_module.create_monitoring_poll(host_id),
        alert_type="baseline_deviation",
        metric="baseline_cpu_percent",
        message="CPU outside its baseline",
        severity="warning",
        dedup_key=f"{host_id}:baseline:cpu_percent",
    )
    notices: list[dict] = []

    async def _resolved(alert: dict) -> None:
        notices.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)

    admin_client(monkeypatch, request)  # runs the app lifespan

    [alert] = await _alerts(host_id)
    assert alert["state"] == "resolved" and alert["cleared_at"]
    assert alert["acknowledged_by"] == db_module.RULE_REMOVED_RESOLVED_BY
    assert not notices
