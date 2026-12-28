"""Capacity alert rules (netcontrol/capacity_alerts.py): the 95th percentile
and days-until-threshold metrics, judged once a day from the daily interface
history.

The trend rows are given in place of the history tier; the rules and alerts
are stored. Invented names only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import capacity_alerts, interface_rules as ir

from snmp_health_fakes import add_host, open_alerts

NOW = datetime(2026, 3, 10, 2, 0, tzinfo=UTC)
P95 = ir.UTILIZATION_P95_METRIC
DAYS = ir.DAYS_TO_THRESHOLD_METRIC


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(monitoring, "_INTERFACE_RULE_STREAKS", {})
    monkeypatch.setitem(state.MONITORING_CONFIG, "critical_links_auto", False)
    monitoring.clear_critical_interface_cache()
    yield
    monitoring.clear_critical_interface_cache()


def _trend(host_id: int, name: str, current: float, slope: float, *, days: int = 30, age: int = 1) -> dict:
    """A trend row whose line reads ``current`` at ``NOW`` and whose newest
    day is ``age`` days back."""
    return {
        "host_id": host_id,
        "if_index": 1 if name == "Te1/1/1" else 2,
        "if_name": name,
        "days": days,
        "slope": slope,
        "intercept": current - slope * NOW.timestamp() / 86400,
        "latest": current,
        "peak": current,
        "latest_day": (NOW - timedelta(days=age)).date().isoformat(),
    }


def _history(monkeypatch, *rows: dict) -> None:
    async def _trends(_start, *, stat="p95", host_ids=None):
        return list(rows)

    monkeypatch.setattr(db, "interface_utilization_trends", _trends)


async def _rule(metric: str, operator: str, value: float, **fields) -> int:
    return await db.create_alert_rule(
        name="Fills up", metric=metric, operator=operator, value=value, interface_scope="all", **fields
    )


async def test_the_percentile_rule_raises_and_resolves(monkeypatch):
    _group, host = await add_host("cisco_ios")
    rule_id = await _rule(P95, ">=", 80)
    key = ir.interface_alert_key(host, P95, rule_id, "Te1/1/1")
    _history(monkeypatch, _trend(host, "Te1/1/1", 91.0, 0.0), _trend(host, "Te1/1/2", 20.0, 0.0))

    assert await capacity_alerts.run_pass(NOW) == {"raised": 1, "failed": 0}
    assert list(await open_alerts(host)) == [key]

    _history(monkeypatch, _trend(host, "Te1/1/1", 40.0, 0.0))
    await capacity_alerts.run_pass(NOW)
    assert await open_alerts(host) == {}


async def test_the_days_rule_raises_and_resolves(monkeypatch):
    _group, host = await add_host("cisco_ios")
    rule_id = await _rule(DAYS, "<=", 30, capacity_threshold_pct=90.0)
    # 70 % rising 1 % a day: 20 days to 90 %.
    _history(monkeypatch, _trend(host, "Te1/1/1", 70.0, 1.0))

    await capacity_alerts.run_pass(NOW)
    (alert,) = (await open_alerts(host)).values()
    assert alert["dedup_key"] == ir.interface_alert_key(host, DAYS, rule_id, "Te1/1/1")
    assert alert["value"] == 20
    assert "days until 90% utilization" in alert["message"]

    # The trend turned: no date any more.
    _history(monkeypatch, _trend(host, "Te1/1/1", 70.0, -1.0))
    await capacity_alerts.run_pass(NOW)
    assert await open_alerts(host) == {}


@pytest.mark.parametrize(("metric", "days"), [(DAYS, capacity_alerts.MIN_ESTIMATE_DAYS - 1), (P95, 30)])
async def test_too_little_or_old_history_raises_nothing(monkeypatch, metric, days):
    _group, host = await add_host("cisco_ios")
    await _rule(metric, ">=" if metric == P95 else "<=", 80)
    # For the percentile: no value for yesterday.
    _history(monkeypatch, _trend(host, "Te1/1/1", 95.0, 1.0, days=days, age=1 if metric == DAYS else 2))
    await capacity_alerts.run_pass(NOW)
    assert await open_alerts(host) == {}


async def test_a_gap_keeps_the_alert_and_a_gone_interface_resolves_it(monkeypatch):
    _group, host = await add_host("cisco_ios")
    await _rule(P95, ">=", 80)
    _history(monkeypatch, _trend(host, "Te1/1/1", 95.0, 0.0))
    await capacity_alerts.run_pass(NOW)

    # No value for yesterday, on this interface or on the whole host.
    other = _trend(host, "Te1/1/2", 10.0, 0.0)
    for rows in ([_trend(host, "Te1/1/1", 10.0, 0.0, age=3), other], [_trend(host, "Te1/1/1", 10.0, 0.0, age=3)], []):
        _history(monkeypatch, *rows)
        await capacity_alerts.run_pass(NOW)
        assert len(await open_alerts(host)) == 1

    _history(monkeypatch, other)
    await capacity_alerts.run_pass(NOW)
    assert await open_alerts(host) == {}


@pytest.mark.parametrize("mode", ["ping", "source", "off"])
@pytest.mark.parametrize("history", [True, False])
async def test_leaving_full_monitoring_resolves_the_alert(monkeypatch, mode, history):
    _group, host = await add_host("cisco_ios")
    rule_id = await _rule(P95, ">=", 80)
    row = _trend(host, "Te1/1/1", 95.0, 0.0)
    _history(monkeypatch, row)
    await capacity_alerts.run_pass(NOW)
    assert len(await open_alerts(host)) == 1
    # An operator's acknowledgement does not keep it from being resolved.
    (alert,) = (await open_alerts(host)).values()
    await db.acknowledge_monitoring_alert(alert["id"], "operator-a")

    await db.set_hosts_monitoring_mode([host], mode)
    _history(monkeypatch, *([row] if history else []))
    assert await capacity_alerts.run_pass(NOW) == {"raised": 0, "failed": 0}
    key = ir.interface_alert_key(host, P95, rule_id, "Te1/1/1")
    assert await db.list_open_monitoring_alert_keys(host, include_held=True) == [], key


async def test_a_host_of_a_not_monitored_kind_is_not_judged(monkeypatch):
    _group, host = await add_host("cisco_ios")
    rule_id = await _rule(P95, ">=", 80)
    _history(monkeypatch, _trend(host, "Te1/1/1", 95.0, 0.0))
    kind_id, _closed = await db.create_monitoring_kind_rule({"device_type": "cisco_ios"}, "operator-a")

    assert await capacity_alerts.run_pass(NOW) == {"raised": 0, "failed": 0}
    assert await open_alerts(host) == {}

    # The choice turned off: the same host and history raise one.
    await db.set_monitoring_kind_rule_enabled(kind_id, False)
    assert await capacity_alerts.run_pass(NOW) == {"raised": 1, "failed": 0}
    assert list(await open_alerts(host)) == [ir.interface_alert_key(host, P95, rule_id, "Te1/1/1")]


async def test_the_pass_is_made_once_a_day_after_the_history_is_ready(monkeypatch):
    covered = {"to": (NOW - timedelta(days=1)).timestamp()}

    async def _coverage(_tier):
        return {"now": NOW.timestamp(), "covered_to": covered["to"]}

    await db.init_db()
    monkeypatch.setattr(db, "get_interface_tier_coverage", _coverage)
    assert await capacity_alerts.scheduled_pass(NOW) is None
    covered["to"] = NOW.timestamp()
    assert await capacity_alerts.scheduled_pass(NOW) == {"raised": 0, "failed": 0}
    assert await capacity_alerts.scheduled_pass(NOW + timedelta(hours=1)) is None
