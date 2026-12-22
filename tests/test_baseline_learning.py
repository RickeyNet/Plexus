"""Baselines learn from the data that exists, and their alerts follow the
poll's rules.

* learning  - the hourly rollups over the whole window, plus the raw
              samples of an hour no rollup covers; each hour's spread is
              pooled with the spread between hours; a rollup without a
              standard deviation reads it from its 95th percentile
* readings  - a baseline with fewer than the rule's ``min_samples``
              samples raises nothing
* alerts    - a group suppression holds, the alert names the host, and a
              poll reads the host at most once
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring
from netcontrol.routes import baseline_alerting

FMT = "%Y-%m-%d %H:%M:%S"


@pytest.fixture(autouse=True)
def _sent(monkeypatch):
    sent: list[dict] = []

    async def _hook(alert: dict) -> None:
        sent.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    return sent


async def _host(hostname: str = "edge-1") -> tuple[int, int]:
    await db_module.init_db()
    group_id = await db_module.create_group("baselines")
    host_id = await db_module.add_host(group_id, hostname, "192.0.2.20")
    return group_id, host_id


async def _exec(sql: str, params: tuple = ()) -> None:
    conn = await db_module.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def _rollup(host_id: int, start: datetime, n: int, avg: float, stddev: float | None, p95: float) -> None:
    await _exec(
        """INSERT INTO metric_rollups (host_id, metric_name, labels_json, time_window, period_start,
               period_end, val_min, val_avg, val_max, val_p95, sample_count, val_stddev)
           VALUES (?, 'cpu_percent', '{}', 'hourly', ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            host_id,
            start.strftime(FMT),
            (start + timedelta(hours=1)).strftime(FMT),
            avg - 3,
            avg,
            avg + 3,
            p95,
            n,
            stddev,
        ),
    )


async def _sample(host_id: int, at: datetime, value: float) -> None:
    await _exec(
        "INSERT INTO metric_samples (host_id, metric_name, value, sampled_at) VALUES (?, 'cpu_percent', ?, ?)",
        (host_id, value, at.isoformat()),
    )


def _any_day(stored: list[dict], hour: int) -> dict:
    [row] = [b for b in stored if b["day_of_week"] == -1 and b["hour_of_day"] == hour]
    return row


# ── learning ─────────────────────────────────────────────────────────────────


async def test_baselines_learn_from_hourly_rollups_and_unrolled_raw_hours():
    _, host_id = await _host()
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    hour = now - timedelta(hours=3)  # a raw hour no rollup covers
    old = hour - timedelta(days=10)  # its raw samples are long gone
    await _rollup(host_id, old, n=4, avg=10.0, stddev=2.0, p95=13.0)
    for minutes, value in ((0, 20.0), (10, 20.0), (20, 22.0), (30, 22.0)):
        await _sample(host_id, hour + timedelta(minutes=minutes), value)
    # An hour both rolled up and still raw counts once, from its rollup.
    covered = hour - timedelta(hours=1)
    await _rollup(host_id, covered, n=3, avg=40.0, stddev=0.0, p95=40.0)
    for minutes in (0, 10, 20):
        await _sample(host_id, covered + timedelta(minutes=minutes), 40.0)
    # Outside the learning window: not learned.
    await _rollup(host_id, hour - timedelta(days=20), n=50, avg=99.0, stddev=1.0, p95=99.0)

    assert await baseline_alerting.compute_baselines_for_host(host_id, "cpu_percent", 14) > 0
    stored = await db_module.get_baselines_for_host(host_id, "cpu_percent")

    pooled = _any_day(stored, hour.hour)
    assert pooled["sample_count"] == 8
    assert pooled["baseline_avg"] == pytest.approx(15.5)
    # Each hour's own spread plus its mean's distance from the pooled mean.
    assert pooled["baseline_stddev"] == pytest.approx(math.sqrt((4 * (4 + 30.25) + 4 * (1 + 30.25)) / 8), abs=1e-3)
    assert pooled["baseline_min"] == 7.0 and pooled["baseline_max"] == 22.0
    assert _any_day(stored, covered.hour)["sample_count"] == 3
    assert all(b["baseline_avg"] < 99 for b in stored)


async def test_a_rollup_without_a_standard_deviation_reads_it_from_its_95th_percentile():
    _, host_id = await _host()
    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=5)
    await _rollup(host_id, start, n=12, avg=10.0, stddev=None, p95=10.0 + 1.645 * 4)

    await baseline_alerting.compute_baselines_for_host(host_id, "cpu_percent", 14)
    row = _any_day(await db_module.get_baselines_for_host(host_id, "cpu_percent"), start.hour)
    assert row["sample_count"] == 12 and row["baseline_stddev"] == pytest.approx(4.0, abs=1e-3)


# ── readings and alerts ──────────────────────────────────────────────────────


async def _baseline_everywhere(host_id: int, samples: int) -> None:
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
            sample_count=samples,
            learning_window_days=14,
        )


async def _rule(**fields) -> int:
    values = {"name": "cpu baseline", "metric_name": "cpu_percent", "min_samples": 100, "cooldown_minutes": 0}
    values.update(fields)
    return await db_module.create_baseline_alert_rule(**values)


async def _poll(host_id: int, value: float, host: dict | None = None, suppressions=None) -> int:
    poll_id = await db_module.create_monitoring_poll(host_id)
    return await baseline_alerting.evaluate_baseline_alerts_for_poll(
        {"host_id": host_id, "cpu_percent": value}, poll_id, host, suppressions
    )


async def _alerts(host_id: int) -> list[dict]:
    return [
        a for a in await db_module.get_monitoring_alerts(host_id=host_id) if a["alert_type"] == "baseline_deviation"
    ]


async def test_a_baseline_with_fewer_than_min_samples_raises_nothing():
    _, host_id = await _host()
    await _baseline_everywhere(host_id, samples=60)
    await _rule(min_samples=100)
    assert await _poll(host_id, 95.0) == 0
    assert await _alerts(host_id) == []

    await _baseline_everywhere(host_id, samples=100)
    assert await _poll(host_id, 95.0) == 1


async def test_a_group_suppression_holds_and_the_alert_names_the_host(_sent):
    group_id, host_id = await _host("core-sw-7")
    await _baseline_everywhere(host_id, samples=200)
    await _rule(group_id=group_id)
    ends = (datetime.now(UTC) + timedelta(hours=1)).strftime(FMT)
    suppression_id = await db_module.create_alert_suppression(
        "quiet group", ends, group_id=group_id, metric="baseline_cpu_percent"
    )

    # Asked of the database, and against the poll cycle's preloaded list.
    assert await _poll(host_id, 95.0) == 0
    active = await db_module.get_active_alert_suppressions()
    assert await _poll(host_id, 95.0, suppressions=active) == 0
    assert await _alerts(host_id) == []

    await db_module.delete_alert_suppression(suppression_id)
    assert await _poll(host_id, 95.0, suppressions=[]) == 1
    [notice] = [s for s in _sent if s.get("alert_type") == "baseline_deviation"]
    assert notice["hostname"] == "core-sw-7"


async def test_a_poll_reads_the_host_at_most_once(monkeypatch):
    group_id, host_id = await _host()
    await _baseline_everywhere(host_id, samples=200)
    for _ in range(3):
        await _rule(group_id=group_id)
    host = await db_module.get_host(host_id)
    reads: list[int] = []
    real_get_host = db_module.get_host

    async def _counted(host_id: int):
        reads.append(host_id)
        return await real_get_host(host_id)

    monkeypatch.setattr(db_module, "get_host", _counted)
    await _poll(host_id, 95.0, host=host)
    assert reads == []
    await _poll(host_id, 95.0)
    assert reads == [host_id]
