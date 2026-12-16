"""IPAM utilization snapshots on a schedule, the forecast of a subnet and
subnet fill alerts (``netcontrol/ipam_snapshots.py``,
``netcontrol/ipam_forecast.py``): the ``ipam_snapshot`` setting and its
API, one pass of the loop, the forecast rule, and how a fill alert is
raised, escalated, kept, resolved and suppressed.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
from datetime import UTC, datetime, timedelta

import netcontrol.app as app_module
import netcontrol.ipam_snapshots as snapshots
import netcontrol.routes.ipam as ipam_routes
import pytest
import routes.database as db_module
from netcontrol.ipam_forecast import (
    FORECAST_LOOKBACK_DAYS,
    FORECAST_MIN_SPAN_DAYS,
    forecast_to_target,
    in_use_pct,
)
from netcontrol.routes import notification_channels, state
from netcontrol.schedule_wake import ScheduleWake, run_on_schedule

from mcp_helpers import admin_client, user_client

GATEWAY_SUBNET = "192.0.2.0/28"  # 14 usable addresses
LONELY_SUBNET = "198.51.100.0/28"  # no device has an address in it


@pytest.fixture
def cfg(monkeypatch) -> dict:
    """The default setting, restored after the test."""
    current = dict(state.IPAM_SNAPSHOT_DEFAULTS)
    monkeypatch.setattr(state, "IPAM_SNAPSHOT_CONFIG", current)
    return current


@pytest.fixture
def alert_db(monkeypatch, cfg) -> dict:
    """A database with a gateway switch of ``GATEWAY_SUBNET``; the events
    sent straight to the notification channels are collected."""
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-fill")
    sent: list[dict] = []

    async def _channels(event: dict) -> None:
        sent.append(event)

    monkeypatch.setattr(notification_channels, "on_alert_created", _channels)

    async def _prepare() -> int:
        await db_module.init_db()
        group_id = await db_module.create_group("fill-core")
        host_id = await db_module.add_host(group_id, "gw-fill-01", "203.0.113.10")
        assert await db_module.replace_host_bindings(
            host_id,
            [
                {
                    "interface": "Vlan20",
                    "interface_key": "vlan20",
                    "address": "192.0.2.1",
                    "prefix_length": 28,
                    "network": GATEWAY_SUBNET,
                    "vrf_name": "",
                    "role": "primary",
                    "protocol": "ipv4",
                    "svi_vid": 20,
                }
            ],
            {},
        )
        return host_id

    host_id = asyncio.run(_prepare())
    return {"host_id": host_id, "sent": sent}


def _row(subnet: str, used: int, total: int = 14, vrf: str = "", inferred: bool = False) -> dict:
    return {"subnet": subnet, "vrf_name": vrf, "total": total, "used": used, "inferred": inferred}


def _evaluate(*rows: dict, complete: bool = True) -> dict[str, int]:
    return asyncio.run(snapshots.evaluate_fill_alerts(list(rows), complete=complete))


def _open_alerts() -> list[dict]:
    async def _read() -> list[dict]:
        db = await db_module.get_db()
        try:
            cursor = await db.execute(
                """SELECT id, host_id, severity, dedup_key, metric, alert_type, occurrence_count, acknowledged
                   FROM monitoring_alerts WHERE metric = ? ORDER BY id""",
                (snapshots.METRIC,),
            )
            return [dict(r) for r in await cursor.fetchall()]
        finally:
            await db.close()

    return [a for a in asyncio.run(_read()) if not a["acknowledged"]]


def _levels() -> dict[tuple[str, str], dict]:
    return {(a["subnet"], a["vrf_name"]): a for a in asyncio.run(db_module.list_ipam_subnet_alerts())}


# ── The setting ─────────────────────────────────────────────────────────────


def test_the_setting_is_clamped_to_its_bounds():
    sanitize = state._sanitize_ipam_snapshot_config
    assert sanitize(None) == state.IPAM_SNAPSHOT_DEFAULTS
    assert sanitize({"interval_hours": 0})["interval_hours"] == state.IPAM_SNAPSHOT_MIN_HOURS
    assert sanitize({"interval_hours": 10_000})["interval_hours"] == state.IPAM_SNAPSHOT_MAX_HOURS
    assert sanitize({"interval_hours": "soon"})["interval_hours"] == 24
    # The warning threshold stays below the critical one.
    clamped = sanitize({"warning_pct": 95, "critical_pct": 90})
    assert (clamped["warning_pct"], clamped["critical_pct"]) == (89, 90)
    assert sanitize({"forecast_days": -3})["forecast_days"] == 0
    assert sanitize({"forecast_days": 9999})["forecast_days"] == state.IPAM_SNAPSHOT_MAX_FORECAST_DAYS
    assert sanitize({"enabled": False, "alerts_enabled": False}) == {
        **state.IPAM_SNAPSHOT_DEFAULTS,
        "enabled": False,
        "alerts_enabled": False,
    }


def test_the_setting_api_is_read_by_ipam_users_and_written_by_admins(monkeypatch, request, cfg):
    woken: list[bool] = []
    monkeypatch.setattr(ipam_routes, "wake_ipam_snapshots", lambda: woken.append(True))
    admin = admin_client(monkeypatch, request)
    reader = user_client(admin, "ipam-fill-reader", features=["ipam"])

    got = reader.get("/api/ipam/snapshot-config")
    assert got.status_code == 200, got.text
    assert got.json()["config"] == state.IPAM_SNAPSHOT_DEFAULTS
    assert reader.put("/api/ipam/snapshot-config", json={"interval_hours": 6}).status_code == 403
    assert woken == []

    saved = admin.put(
        "/api/ipam/snapshot-config",
        json={"interval_hours": 6, "warning_pct": 70, "critical_pct": 85, "forecast_days": 14},
    )
    assert saved.status_code == 200, saved.text
    expected = {**state.IPAM_SNAPSHOT_DEFAULTS, "interval_hours": 6, "warning_pct": 70, "critical_pct": 85}
    expected["forecast_days"] = 14
    assert saved.json()["config"] == expected
    assert woken == [True]
    assert asyncio.run(db_module.get_auth_setting("ipam_snapshot")) == expected

    # Out of bounds: 422; a warning threshold not below the critical one: 400.
    assert admin.put("/api/ipam/snapshot-config", json={"interval_hours": 0}).status_code == 422
    assert admin.put("/api/ipam/snapshot-config", json={"critical_pct": 101}).status_code == 422
    crossed = admin.put("/api/ipam/snapshot-config", json={"warning_pct": 90})
    assert crossed.status_code == 400
    assert "warning_pct" in crossed.json()["detail"]["fields"]
    assert asyncio.run(db_module.get_auth_setting("ipam_snapshot")) == expected

    # A restart: memory back to the defaults, then the startup load.
    state.IPAM_SNAPSHOT_CONFIG = dict(state.IPAM_SNAPSHOT_DEFAULTS)
    asyncio.run(app_module._load_persisted_security_settings())
    assert admin.get("/api/ipam/snapshot-config").json()["config"] == expected


def test_turning_the_alerts_off_resolves_the_open_ones(monkeypatch, request, cfg):
    monkeypatch.setattr(ipam_routes, "wake_ipam_snapshots", lambda: None)
    admin = admin_client(monkeypatch, request)
    asyncio.run(
        db_module.save_ipam_subnet_alerts(
            [{"subnet": LONELY_SUBNET, "vrf_name": "", "level": "warning", "in_use_pct": 85.0}]
        )
    )
    assert admin.put("/api/ipam/snapshot-config", json={"alerts_enabled": False}).status_code == 200
    assert _levels() == {}


# ── The loop ────────────────────────────────────────────────────────────────


def test_a_scheduled_pass_runs_once_per_interval(monkeypatch, alert_db):
    passes: list[bool] = []

    async def _pass() -> dict[str, int]:
        passes.append(True)
        return {"snapshots": 0, "raised": 0, "escalated": 0, "resolved": 0, "suppressed": 0}

    monkeypatch.setattr(snapshots, "run_snapshot_pass", _pass)
    assert asyncio.run(snapshots.scheduled_pass()) is not None
    # Not due again until the interval has passed, whichever process asks.
    assert asyncio.run(snapshots.scheduled_pass()) is None
    assert passes == [True]


def test_a_snapshot_pass_stores_every_subnet_and_judges_it(monkeypatch, alert_db):
    async def _no_topology() -> list[dict]:
        return []

    monkeypatch.setattr(snapshots, "_topology_subnets", _no_topology)

    async def _fill() -> None:
        group_id = await db_module.create_group("fill-clients")
        for n in range(2, 15):  # .2 to .14: with the gateway's .1 not a host, 13 of 14
            await db_module.add_host(group_id, f"client-{n:02d}", f"192.0.2.{n}")

    asyncio.run(_fill())
    result = asyncio.run(snapshots.run_snapshot_pass())
    assert result["snapshots"] >= 1 and result["raised"] == 1
    stored = asyncio.run(db_module.list_subnet_utilization(GATEWAY_SUBNET, ""))
    assert len(stored) == 1 and stored[0]["used"] == 13 and stored[0]["in_use_pct"] == in_use_pct(13, 14)
    assert _levels()[(GATEWAY_SUBNET, "")]["level"] == "critical"
    [alert] = _open_alerts()
    assert (alert["host_id"], alert["severity"]) == (alert_db["host_id"], "critical")
    # The guessed /24 of the gateway's management address is snapshotted, never judged.
    assert ("203.0.113.0/24", "") not in _levels()


@pytest.mark.asyncio
async def test_run_on_schedule_passes_on_a_wake_only_when_enabled():
    wake = ScheduleWake()
    enabled = {"on": False}
    ran = asyncio.Event()

    async def _pass() -> None:
        ran.set()

    task = asyncio.create_task(
        run_on_schedule(wake, lambda: 3600, lambda: enabled["on"], _pass, name="test", pass_on_wake=True)
    )
    try:
        await asyncio.sleep(0.05)
        wake.wake()
        await asyncio.sleep(0.05)
        assert not ran.is_set()
        enabled["on"] = True
        wake.wake()
        await asyncio.wait_for(ran.wait(), timeout=5)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_the_snapshot_loop_looks_at_once_when_the_setting_changes(monkeypatch, cfg):
    ran = asyncio.Event()

    async def _scheduled() -> None:
        ran.set()

    monkeypatch.setattr(snapshots, "scheduled_pass", _scheduled)
    task = asyncio.create_task(snapshots.ipam_snapshot_loop())
    try:
        await asyncio.sleep(0.05)
        assert not ran.is_set()  # CHECK_SECONDS away
        snapshots.wake_ipam_snapshots()
        await asyncio.wait_for(ran.wait(), timeout=5)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


# ── The forecast ────────────────────────────────────────────────────────────


def _daily(percents: list[float], step_days: float = 1.0) -> list[tuple[str, float]]:
    """One snapshot every ``step_days`` at the percents given, oldest first."""
    base = datetime(2026, 1, 1, 8)
    return [((base + timedelta(days=step_days * i)).isoformat(), pct) for i, pct in enumerate(percents)]


def _rising(days: int, start_pct: float, per_day: float) -> list[tuple[str, float]]:
    return _daily([start_pct + per_day * d for d in range(days)])


def test_the_forecast_needs_enough_points_and_a_rising_line():
    rising = _rising(15, 50, 2)  # 78% on the last day, 2 points a day
    assert forecast_to_target(rising, 90, min_points=16) is None
    forecast = forecast_to_target(rising, 90)
    assert forecast is not None and forecast.points == 15
    assert forecast.slope_pct_per_day == pytest.approx(2.0)
    assert forecast.days_to_target == pytest.approx(6.0)
    flat = forecast_to_target(_rising(15, 40, 0), 90)
    assert flat is not None and flat.days_to_target is None
    past = forecast_to_target(_rising(15, 78, 1), 90)  # 92% on the last day
    assert past is not None and past.days_to_target is None
    # A time that does not parse counts as a point, not in the fit.
    odd = forecast_to_target([("not a time", 10.0), *rising], 90)
    assert odd is not None and odd.points == 16 and odd.days_to_target == pytest.approx(6.0)


def test_the_forecast_needs_two_weeks_of_history():
    # The third daily snapshot finds 29 of 254 addresses in use where the
    # first two found none: three days say nothing about growth.
    assert forecast_to_target(_daily([0.0, 0.0, in_use_pct(29, 254)]), 90) is None
    # A snapshot every day, the first and the last under two weeks apart.
    assert forecast_to_target(_rising(FORECAST_MIN_SPAN_DAYS, 10, 5), 90) is None
    assert forecast_to_target(_rising(FORECAST_MIN_SPAN_DAYS + 1, 10, 5), 90) is not None
    # Two weeks apart, on two days only.
    assert forecast_to_target(_daily([10.0, 45.0], step_days=14), 90) is None
    weekly = forecast_to_target(_daily([10.0, 27.5, 45.0], step_days=7), 90)
    assert weekly is not None and weekly.slope_pct_per_day == pytest.approx(2.5)
    assert weekly.days_to_target == pytest.approx(18.0)


def test_a_jump_or_a_weekly_rhythm_is_no_trend():
    # One jump, flat before it and after it. Yesterday's does not move the rate.
    recent = forecast_to_target(_daily([5.0] * 14 + [45.0]), 90)
    assert recent is not None and recent.slope_pct_per_day == 0 and recent.days_to_target is None
    # One in the middle of the window does, but the subnet has not risen for a week.
    earlier = forecast_to_target(_daily([5.0] * 8 + [45.0] * 8), 90)
    assert earlier is not None and earlier.slope_pct_per_day > 0 and earlier.days_to_target is None
    # An office subnet, emptier at the weekend, from a Friday to the Friday two weeks on.
    week = [40.0, 10.0, 10.0, 40.0, 40.0, 40.0, 40.0]
    office = forecast_to_target(_daily([*week, *week, 40.0]), 90)
    assert office is not None and office.slope_pct_per_day == 0 and office.days_to_target is None
    # The same rhythm on a subnet that gains a point a day is still growth.
    growing = forecast_to_target(_daily([pct + day for day, pct in enumerate([*week, *week, 40.0])]), 90)
    assert growing is not None and growing.slope_pct_per_day == pytest.approx(1.0)
    assert growing.days_to_target == pytest.approx(36.0)  # 54% on the last day


def test_the_forecast_takes_the_peak_of_each_day():
    # Four snapshots a day: 5% at night, the busiest hour a point higher each day.
    base = datetime(2026, 1, 1)
    samples = [
        ((base + timedelta(days=day, hours=hour)).isoformat(), pct)
        for day in range(15)
        for hour, pct in ((0, 5.0), (6, 20.0), (12, 40.0 + day), (18, 20.0))
    ]
    forecast = forecast_to_target(samples, 90)
    assert forecast is not None and forecast.points == 60
    assert forecast.slope_pct_per_day == pytest.approx(1.0)
    # From the newest day's peak (54%), not its last snapshot (20%).
    assert forecast.newest_pct == 54.0 and forecast.days_to_target == pytest.approx(36.0)


def test_in_use_percent():
    assert in_use_pct(7, 14) == 50.0
    assert in_use_pct(3, 0) == 0.0
    assert in_use_pct(20, 14) == 100.0


async def _store_points(subnet: str, used_by_day: list[int], total: int = 14, vrf: str = "") -> None:
    db = await db_module.get_db()
    try:
        now = datetime.now(UTC).replace(tzinfo=None)
        last = len(used_by_day) - 1
        for day, used in enumerate(used_by_day):
            await db.execute(
                """INSERT INTO ipam_subnet_utilization
                       (subnet, vrf_name, total, used, reserved, pending, free, utilization_pct, captured_at)
                   VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?)""",
                (
                    subnet,
                    vrf,
                    total,
                    used,
                    total - used,
                    used * 100.0 / total,
                    (now - timedelta(days=last - day)).isoformat(),
                ),
            )
        await db.commit()
    finally:
        await db.close()


# One more address every two days for two weeks: 7 of 14 in use on the last day.
_TWO_WEEKS_RISING = [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7]


def test_the_report_and_the_forecast_of_a_subnet_agree(alert_db):
    asyncio.run(_store_points(LONELY_SUBNET, _TWO_WEEKS_RISING))
    [report] = [
        r
        for r in asyncio.run(db_module.generate_ipam_forecast_report_data(target_pct=90.0))
        if r["subnet"] == LONELY_SUBNET
    ]
    forecast = asyncio.run(snapshots.subnet_forecast(LONELY_SUBNET, ""))
    # Neither reserved nor pending: the in-use percent is the utilization.
    assert forecast is not None and forecast["points"] == report["samples"] == 15
    assert forecast["target_pct"] == 90.0 and forecast["current_pct"] == in_use_pct(7, 14)
    assert forecast["days_to_target"] == pytest.approx(report["days_to_target"], abs=0.1)
    assert forecast["projected_at"] and not forecast["reached"]
    assert asyncio.run(snapshots.subnet_forecast(GATEWAY_SUBNET, "")) is None
    # A history too short for a forecast: none here, insufficient data in the report.
    asyncio.run(_store_points(GATEWAY_SUBNET, [2, 3, 4, 5, 6]))
    assert asyncio.run(snapshots.subnet_forecast(GATEWAY_SUBNET, "")) is None
    [young] = [r for r in asyncio.run(db_module.generate_ipam_forecast_report_data()) if r["subnet"] == GATEWAY_SUBNET]
    assert (young["samples"], young["status"], young["days_to_target"]) == (5, "insufficient_data", None)


def test_the_utilization_api_adds_the_forecast_and_alert_of_one_subnet(monkeypatch, request, cfg):
    admin = admin_client(monkeypatch, request)
    asyncio.run(_store_points(LONELY_SUBNET, [used + 5 for used in _TWO_WEEKS_RISING]))
    asyncio.run(
        db_module.save_ipam_subnet_alerts(
            [{"subnet": LONELY_SUBNET, "vrf_name": "", "level": "warning", "reason": "threshold", "in_use_pct": 85.71}]
        )
    )
    body = admin.get("/api/ipam/utilization", params={"subnet": LONELY_SUBNET}).json()
    assert body["count"] == 15 and body["snapshots"][0]["in_use_pct"] == in_use_pct(12, 14)
    assert body["forecast"]["points"] == 15 and body["forecast"]["target_pct"] == 90.0
    assert body["forecast"]["days_to_target"] is not None
    assert body["alert"]["level"] == "warning" and body["alert"]["since"]
    # Every subnet: no forecast or alert keys; an unknown one: both null.
    assert "forecast" not in admin.get("/api/ipam/utilization").json()
    other = admin.get("/api/ipam/utilization", params={"subnet": "203.0.113.0/28"}).json()
    assert (other["forecast"], other["alert"]) == (None, None)


# ── Snapshot times ──────────────────────────────────────────────────────────
#
# ``captured_at`` holds the text of the column's ``NOW()`` default
# (``2026-01-02 03:04:05.6+00``); the windows, filters and the prune compare
# it with a moment as a time, so a snapshot of the cutoff's own day is on
# the right side of it.

_MINUTE_AFTER_DAYS_AGO = "NOW() - make_interval(days => CAST(? AS INTEGER)) + make_interval(mins => 1)"
_MINUTE_BEFORE_DAYS_AGO = "NOW() - make_interval(days => CAST(? AS INTEGER)) - make_interval(mins => 1)"


async def _store_captured(subnet: str, used: int, captured_sql: str, *args, total: int = 14) -> None:
    """One snapshot of ``subnet`` captured at the SQL time ``captured_sql``
    (taking ``args``), stored as the ``NOW()`` default stores it."""
    db = await db_module.get_db()
    try:
        await db.execute(
            "INSERT INTO ipam_subnet_utilization"
            " (subnet, vrf_name, total, used, reserved, pending, free, utilization_pct, captured_at)"
            f" VALUES (?, '', ?, ?, 0, 0, ?, ?, ({captured_sql})::text)",
            (subnet, total, used, total - used, used * 100.0 / total, *args),
        )
        await db.commit()
    finally:
        await db.close()


def test_the_forecast_window_starts_at_its_moment_not_its_day(alert_db):
    asyncio.run(_store_captured(LONELY_SUBNET, 3, _MINUTE_AFTER_DAYS_AGO, FORECAST_LOOKBACK_DAYS))
    asyncio.run(_store_captured(LONELY_SUBNET, 2, _MINUTE_BEFORE_DAYS_AGO, FORECAST_LOOKBACK_DAYS))
    points = asyncio.run(
        db_module.list_subnet_utilization_points(FORECAST_LOOKBACK_DAYS, subnet=LONELY_SUBNET, vrf_name="")
    )
    assert [p["used"] for p in points] == [3]
    every = asyncio.run(db_module.list_subnet_utilization_points(FORECAST_LOOKBACK_DAYS))
    assert [p["used"] for p in every if p["subnet"] == LONELY_SUBNET] == [3]
    [report] = [r for r in asyncio.run(db_module.generate_ipam_forecast_report_data()) if r["subnet"] == LONELY_SUBNET]
    assert report["samples"] == 1


def test_the_yearly_prune_keeps_a_snapshot_younger_than_a_year(alert_db):
    asyncio.run(_store_captured(LONELY_SUBNET, 5, _MINUTE_AFTER_DAYS_AGO, 365))
    asyncio.run(_store_captured(LONELY_SUBNET, 4, _MINUTE_BEFORE_DAYS_AGO, 365))
    assert asyncio.run(db_module.prune_subnet_utilization(365)) == 1
    assert [s["used"] for s in asyncio.run(db_module.list_subnet_utilization(LONELY_SUBNET, ""))] == [5]


def test_the_utilization_since_and_until_are_times_in_any_iso_form(monkeypatch, request, cfg):
    admin = admin_client(monkeypatch, request)
    for used, at in ((6, "2026-07-09T09:59:59Z"), (7, "2026-07-09T10:00:00Z"), (8, "2026-07-09T10:00:01Z")):
        asyncio.run(_store_captured(LONELY_SUBNET, used, "CAST(? AS TIMESTAMPTZ)", at))

    def used(**window: str) -> list[int]:
        resp = admin.get("/api/ipam/utilization", params={"subnet": LONELY_SUBNET, "vrf": "", **window})
        assert resp.status_code == 200, resp.text
        return [s["used"] for s in resp.json()["snapshots"]]

    assert used(since="2026-07-09T10:00:00Z") == [8, 7]
    assert used(since="2026-07-09T12:00:00+02:00") == [8, 7]  # 10:00 UTC
    assert used(since="2026-07-09 10:00:00.5") == [8]  # a space and no offset: UTC
    assert used(until="2026-07-09 10:00:00") == [7, 6]
    assert used(until="2026-07-09T05:00:00-05:00") == [7, 6]
    assert used(since="2026-07-09T09:59:59Z", until="2026-07-09T10:00:00.000Z") == [7, 6]
    for window in ({"since": "soon"}, {"until": "2026-07-09T25:00:00Z"}):
        resp = admin.get("/api/ipam/utilization", params={"subnet": LONELY_SUBNET, **window})
        assert resp.status_code == 400, (window, resp.text)
        assert f"Invalid {next(iter(window))}" in resp.json()["error"]["message"]


# ── Fill alerts ─────────────────────────────────────────────────────────────


def test_a_fill_alert_is_raised_kept_escalated_and_resolved(alert_db):
    host_id = alert_db["host_id"]
    key = snapshots.alert_key(GATEWAY_SUBNET, "")

    # 12 of 14 (85.7%): a warning on the gateway.
    assert _evaluate(_row(GATEWAY_SUBNET, 12))["raised"] == 1
    [alert] = _open_alerts()
    assert (alert["host_id"], alert["severity"], alert["dedup_key"]) == (host_id, "warning", key)
    assert alert["alert_type"] == snapshots.ALERT_TYPE
    assert _levels()[(GATEWAY_SUBNET, "")]["level"] == "warning"

    # Still there: nothing new, the same alert.
    assert _evaluate(_row(GATEWAY_SUBNET, 12))["raised"] == 0
    assert [(a["id"], a["occurrence_count"]) for a in _open_alerts()] == [(alert["id"], alert["occurrence_count"])]

    # 13 of 14 (92.9%): the same alert, now critical; its escalated notice
    # goes through the alert hook (tests/test_alert_escalation_notice.py),
    # not straight to the channels.
    assert _evaluate(_row(GATEWAY_SUBNET, 13))["escalated"] == 1
    [escalated] = _open_alerts()
    assert (escalated["id"], escalated["severity"]) == (alert["id"], "critical")
    assert [e for e in alert_db["sent"] if e["dedup_key"] == key] == []

    # 11 of 14 (78.6%): below the warning threshold but within 5 points: still critical.
    assert _evaluate(_row(GATEWAY_SUBNET, 11)) == {"raised": 0, "escalated": 0, "resolved": 0, "suppressed": 0}
    assert _levels()[(GATEWAY_SUBNET, "")]["level"] == "critical"

    # 10 of 14 (71.4%): 5 points below: resolved.
    assert _evaluate(_row(GATEWAY_SUBNET, 10))["resolved"] == 1
    assert _open_alerts() == [] and _levels() == {}


def test_a_subnet_with_no_gateway_alerts_the_channels(alert_db):
    assert _evaluate(_row(LONELY_SUBNET, 13))["raised"] == 1
    assert _open_alerts() == []
    [event] = [e for e in alert_db["sent"] if e["metric"] == snapshots.METRIC]
    assert event["severity"] == "critical" and event["host_id"] is None
    assert event["dedup_key"] == snapshots.alert_key(LONELY_SUBNET, "")
    assert LONELY_SUBNET in event["message"]


def test_tiny_empty_and_guessed_subnets_are_not_judged(alert_db):
    counts = _evaluate(
        _row("192.0.2.64/31", 2, total=2),
        _row("192.0.2.70/32", 1, total=1),
        _row("2001:db8::/127", 2, total=2),
        _row("198.51.100.128/28", 0, total=0),
        _row("203.0.113.0/24", 250, total=254, inferred=True),
    )
    assert counts["raised"] == 0 and _levels() == {}


def test_a_subnet_gone_from_the_pass_resolves_its_alert(alert_db):
    _evaluate(_row(GATEWAY_SUBNET, 12), _row(LONELY_SUBNET, 12))
    assert set(_levels()) == {(GATEWAY_SUBNET, ""), (LONELY_SUBNET, "")}
    # A pass without topology is not complete: nothing it lacks resolves.
    _evaluate(_row(GATEWAY_SUBNET, 12), complete=False)
    assert set(_levels()) == {(GATEWAY_SUBNET, ""), (LONELY_SUBNET, "")}
    assert _evaluate(_row(GATEWAY_SUBNET, 12))["resolved"] == 1
    assert set(_levels()) == {(GATEWAY_SUBNET, "")}


def test_a_subnet_forecast_to_fill_soon_is_a_warning(alert_db, cfg):
    # 1 more address every two days: 7 of 14 (50%) today, 90% in about 11.2 days.
    asyncio.run(_store_points(LONELY_SUBNET, _TWO_WEEKS_RISING))
    assert _evaluate(_row(LONELY_SUBNET, 7))["raised"] == 1
    level = _levels()[(LONELY_SUBNET, "")]
    assert (level["level"], level["reason"]) == ("warning", "forecast")
    assert level["days_to_target"] == pytest.approx(11.2, abs=0.1)
    [event] = [e for e in alert_db["sent"] if e["metric"] == snapshots.METRIC]
    assert "forecast to reach 90%" in event["message"]

    # Forecast alerts off: the subnet is far below the thresholds.
    cfg["forecast_days"] = 0
    assert _evaluate(_row(LONELY_SUBNET, 7))["resolved"] == 1


def test_a_few_days_of_snapshots_raise_no_forecast_alert(alert_db):
    # The third daily snapshot finds 29 of 254 addresses (11.42%) where the
    # first two found none. A line through them reaches 90% in 14 days.
    office = "203.0.113.0/24"
    asyncio.run(_store_points(office, [0, 0, 29], total=254))
    quiet = {"raised": 0, "escalated": 0, "resolved": 0, "suppressed": 0}
    assert _evaluate(_row(office, 29, total=254)) == quiet
    assert _levels() == {} and alert_db["sent"] == []

    # Nor does a subnet that rose in one step and has stood still for a week since.
    asyncio.run(_store_points(LONELY_SUBNET, [1] * 8 + [7] * 8))
    assert _evaluate(_row(office, 29, total=254), _row(LONELY_SUBNET, 7)) == quiet

    # A forecast warning raised on such a history resolves at the next pass.
    asyncio.run(
        db_module.save_ipam_subnet_alerts(
            [
                {
                    "subnet": office,
                    "vrf_name": "",
                    "level": "warning",
                    "reason": "forecast",
                    "in_use_pct": 11.42,
                    "days_to_target": 13.8,
                }
            ]
        )
    )
    assert _evaluate(_row(office, 29, total=254), _row(LONELY_SUBNET, 7))["resolved"] == 1
    assert _levels() == {}


def test_a_suppression_of_the_metric_holds_the_alert(alert_db):
    ends = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    asyncio.run(db_module.create_alert_suppression("fill window", ends, metric=snapshots.METRIC))
    counts = _evaluate(_row(GATEWAY_SUBNET, 13), _row(LONELY_SUBNET, 13))
    assert counts["suppressed"] == 2 and counts["raised"] == 0
    assert _open_alerts() == [] and alert_db["sent"] == []


def test_turning_the_alerts_off_in_a_pass_clears_them(alert_db, cfg):
    _evaluate(_row(GATEWAY_SUBNET, 12))
    assert _open_alerts()
    cfg["alerts_enabled"] = False
    assert _evaluate(_row(GATEWAY_SUBNET, 13))["resolved"] == 1
    assert _open_alerts() == [] and _levels() == {}


def test_the_fill_level_rule():
    rule = {"warning_pct": 80, "critical_pct": 90}
    assert snapshots.fill_level(79.9, None, rule) == "ok"
    assert snapshots.fill_level(80, None, rule) == "warning"
    assert snapshots.fill_level(90, "warning", rule) == "critical"
    assert snapshots.fill_level(76, "critical", rule) == "critical"
    assert snapshots.fill_level(74.9, "warning", rule) == "ok"
    assert snapshots.fill_level(40, None, rule, due=True) == "warning"
    assert snapshots.judged("192.0.2.0/30", 2) and not snapshots.judged("192.0.2.0/31", 2)
    assert not snapshots.judged(str(ipaddress.ip_network("2001:db8::/128")), 1)
