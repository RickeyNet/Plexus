"""The learned normal band of a host's metric, as its chart draws it.

* covering rule - the host's own rule before its group's before a global one
* bands         - one per hour of the week, picked as the deviation alert
                  picks its baseline, widened by the rule's sensitivity
* chart route   - the band of the covering rule, 2 sigma with none
"""

from __future__ import annotations

import routes.database as db_module
from netcontrol.routes import baseline_alerting
from netcontrol.routes.baseline_alerting import baseline_bands, covering_rule

from mcp_helpers import admin_client


class _TokenRequest:
    """A route function called directly: counts as the API token (unrestricted)."""

    cookies: dict = {}


def _baseline(dow: int, hour: int, avg: float, stddev: float, samples: int) -> dict:
    return {
        "day_of_week": dow,
        "hour_of_day": hour,
        "baseline_avg": avg,
        "baseline_stddev": stddev,
        "sample_count": samples,
    }


# ── covering rule ────────────────────────────────────────────────────────────


def test_the_hosts_own_rule_comes_before_its_groups_and_a_global_one():
    host = {"id": 7, "group_id": 3}
    global_rule = {"id": 1, "metric_name": "cpu_percent", "enabled": True}
    group_rule = {"id": 2, "metric_name": "cpu_percent", "group_id": 3, "enabled": True}
    host_rule = {"id": 3, "metric_name": "cpu_percent", "host_id": 7, "enabled": True}
    other_host = {"id": 4, "metric_name": "cpu_percent", "host_id": 8, "enabled": True}
    other_metric = {"id": 5, "metric_name": "memory_percent", "host_id": 7, "enabled": True}

    rules = [global_rule, group_rule, host_rule, other_host, other_metric]
    assert covering_rule(rules, host, "cpu_percent") is host_rule
    assert covering_rule([global_rule, group_rule, other_host], host, "cpu_percent") is group_rule
    assert covering_rule([global_rule, other_host], host, "cpu_percent") is global_rule
    assert covering_rule([other_host, other_metric], host, "cpu_percent") is None
    assert covering_rule([{**host_rule, "enabled": False}], host, "cpu_percent") is None


# ── bands ────────────────────────────────────────────────────────────────────


def test_each_hour_of_the_week_uses_its_days_baseline_else_the_any_day_one():
    baselines = [
        _baseline(-1, 9, avg=50.0, stddev=5.0, samples=200),
        _baseline(0, 9, avg=80.0, stddev=4.0, samples=200),  # Monday 09:00
        _baseline(1, 9, avg=10.0, stddev=1.0, samples=20),  # too few samples: any-day used
        _baseline(-1, 10, avg=30.0, stddev=0.0, samples=200),  # no spread: no band
        _baseline(-1, 11, avg=1.0, stddev=2.0, samples=200),  # the lower edge stays at 0
    ]
    bands = baseline_bands(baselines, sensitivity=3.0, min_samples=100)

    assert len(bands) == 7 * 24
    monday_9 = bands[0 * 24 + 9]
    assert monday_9 is not None
    assert (monday_9["lower"], monday_9["upper"], monday_9["any_day"]) == (68.0, 92.0, False)
    tuesday_9 = bands[1 * 24 + 9]
    assert tuesday_9 is not None
    assert (tuesday_9["lower"], tuesday_9["upper"], tuesday_9["any_day"]) == (35.0, 65.0, True)
    assert bands[2 * 24 + 10] is None
    assert bands[3 * 24 + 8] is None
    eleven = bands[4 * 24 + 11]
    assert eleven is not None and (eleven["lower"], eleven["upper"]) == (0.0, 7.0)


# ── chart route ──────────────────────────────────────────────────────────────


async def _host() -> tuple[int, int]:
    await db_module.init_db()
    group_id = await db_module.create_group("band")
    host_id = await db_module.add_host(group_id, "edge-9", "192.0.2.30")
    for hour in range(24):
        await db_module.upsert_metric_baseline(
            host_id=host_id,
            metric_name="cpu_percent",
            day_of_week=-1,
            hour_of_day=hour,
            baseline_avg=50.0,
            baseline_stddev=5.0,
            baseline_min=40.0,
            baseline_max=60.0,
            baseline_p95=58.0,
            sample_count=200,
            learning_window_days=14,
        )
    return group_id, host_id


async def test_the_chart_draws_two_sigma_with_no_rule_and_the_covering_rules_band_with_one():
    group_id, host_id = await _host()

    chart = await baseline_alerting.get_baseline_chart_data(_TokenRequest(), host_id, "cpu_percent")
    assert chart["rule"] is None and chart["sensitivity"] == 2.0
    assert len(chart["bands"]) == 168 and len(chart["hours"]) == 24
    assert (chart["bands"][5]["lower"], chart["bands"][5]["upper"]) == (40.0, 60.0)
    assert chart["hours"][5]["upper"] == 60.0

    rule_id = await db_module.create_baseline_alert_rule(
        name="cpu wide", metric_name="cpu_percent", group_id=group_id, sensitivity=3.0, min_samples=100
    )
    chart = await baseline_alerting.get_baseline_chart_data(_TokenRequest(), host_id, "cpu_percent")
    assert chart["rule"] == {"id": rule_id, "name": "cpu wide"}
    assert (chart["sensitivity"], chart["min_samples"]) == (3.0, 100)
    assert (chart["bands"][5]["lower"], chart["bands"][5]["upper"]) == (35.0, 65.0)

    # A rule asking more samples than the baselines have: no band at all.
    await db_module.update_baseline_alert_rule(rule_id, min_samples=500)
    chart = await baseline_alerting.get_baseline_chart_data(_TokenRequest(), host_id, "cpu_percent")
    assert all(b is None for b in chart["bands"])


async def test_a_metric_with_no_baseline_has_no_band():
    _, host_id = await _host()
    chart = await baseline_alerting.get_baseline_chart_data(_TokenRequest(), host_id, "memory_percent")
    assert all(b is None for b in chart["bands"])
    assert all(h["upper"] is None for h in chart["hours"])


# ── rule edits over HTTP ─────────────────────────────────────────────────────


def test_a_rule_can_be_widened_to_every_device_and_rejects_nonsense(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group_id = admin.post("/api/inventory", json={"name": "band-edit"}).json()["id"]
    resp = admin.post("/api/baseline-rules", json={"name": "cpu", "metric_name": "cpu_percent", "group_id": group_id})
    assert resp.status_code == 201, resp.text
    rule_id = resp.json()["id"]

    resp = admin.put(f"/api/baseline-rules/{rule_id}", json={"group_id": None, "sensitivity": 3})
    assert resp.status_code == 200, resp.text
    assert (resp.json()["group_id"], resp.json()["sensitivity"]) == (None, 3)
    # Leaving a field out keeps it.
    assert admin.put(f"/api/baseline-rules/{rule_id}", json={"name": "cpu 2"}).json()["sensitivity"] == 3

    for bad in ({"sensitivity": 0}, {"severity": "loud"}, {"learning_days": 0}, {"cooldown_minutes": -1}):
        assert admin.put(f"/api/baseline-rules/{rule_id}", json=bad).status_code == 422, bad
    assert admin.post("/api/baseline-rules", json={"name": "", "metric_name": "cpu_percent"}).status_code == 422
