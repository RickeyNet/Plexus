"""Tests for Plexus reporting its own poller (``netcontrol.poller_health``,
``routes/db/poller_health.py``, migration 0196). Invented data only.

Covers:
  * sweeps     - a scheduled and a manual sweep store their figures (targets,
                 due, polled, failed, late, not due); old rows age out
  * heartbeats - a finished and a failed pass of a loop; the scheduled
                 loop body (``run_on_schedule``) reports its passes; a
                 registered task that died is named with its exception
  * the alert  - raised once (about Plexus itself, no host) when the poll
                 loop has not finished a sweep in the set intervals,
                 resolved by a sweep and when polling is turned off; a
                 global suppression holds it back; the setting's bounds
  * the API    - admins read the System health view; other users get 403
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import alert_guidance, poller_health
from netcontrol.schedule_wake import ScheduleWake, run_on_schedule

from mcp_helpers import admin_client, user_client
from test_poll_intervals import _host, sweep  # noqa: F401 - the fixture is used by name

# ── Sweep figures ────────────────────────────────────────────────────────────


async def test_a_sweep_stores_its_figures(sweep):  # noqa: F811
    sweep.fleet.extend([_host(1), _host(2, interval=3600)])
    await sweep.run()
    sweep.advance(301)
    await sweep.run()
    newest, first = await db.list_poll_sweeps(5)
    assert (first["targets"], first["due"], first["polled"], first["not_due"], first["manual"]) == (2, 2, 2, 0, 0)
    assert (newest["targets"], newest["due"], newest["polled"], newest["not_due"]) == (2, 1, 1, 1)
    assert newest["failed"] == 0 and newest["late"] == 0
    assert newest["duration_seconds"] >= 0


async def test_a_manual_sweep_is_stored_as_manual(sweep):  # noqa: F811
    sweep.fleet.append(_host(1))
    await sweep.run(force=True)
    (row,) = await db.list_poll_sweeps(5)
    assert row["manual"] == 1 and row["polled"] == 1
    assert await db.list_poll_sweeps(5, manual=False) == []


async def test_a_host_due_more_than_an_interval_ago_is_counted_late(sweep):  # noqa: F811
    sweep.fleet.extend([_host(1), _host(2)])
    await sweep.run()
    sweep.advance(700)  # more than two intervals of 300 s
    await sweep.run()
    newest = (await db.list_poll_sweeps(1))[0]
    assert newest["late"] == 2


async def test_old_sweeps_age_out():
    await db.record_poll_sweep(1.5, False, {"targets": 3, "polled": 3})
    await db.record_poll_sweep(2.0, False, {"targets": 3, "polled": 2, "failed": 1})
    conn = await db.get_db()
    try:
        await conn.execute(
            "UPDATE poll_sweeps SET finished_at = NOW() - INTERVAL '40 days' WHERE duration_seconds = ?", (1.5,)
        )
        await conn.commit()
    finally:
        await conn.close()
    assert await db.delete_old_poll_sweeps(30) == 1
    (row,) = await db.list_poll_sweeps(5)
    assert (row["polled"], row["failed"]) == (2, 1)


# ── Heartbeats ───────────────────────────────────────────────────────────────


async def test_a_pass_stores_its_heartbeat_and_a_failure_its_exception_class():
    async def ok():
        return 7

    async def broken():
        raise ConnectionError("secret detail")

    assert await poller_health.timed_pass("demo_loop", ok) == 7
    with pytest.raises(ConnectionError):
        await poller_health.timed_pass("demo_loop", broken)
    row = (await db.get_loop_heartbeats())["demo_loop"]
    assert row["passes"] == 1 and row["failures"] == 1
    assert row["last_finished_at"] is not None and row["last_failed_at"] is not None
    # The class only, never the exception's text.
    assert row["last_error"] == "ConnectionError"


async def test_the_scheduled_loop_body_reports_its_passes(monkeypatch):
    ran = asyncio.Event()
    stored = asyncio.Event()
    record_pass = poller_health.record_pass

    async def run_pass():
        ran.set()

    async def record_and_tell(*args):
        await record_pass(*args)
        stored.set()

    # One pass, then a long wait, and the cancel comes once the heartbeat is
    # stored: it must never land in the middle of a database write.
    monkeypatch.setattr(poller_health, "record_pass", record_and_tell)
    task = asyncio.create_task(
        run_on_schedule(
            ScheduleWake(), lambda: 3600.0 if ran.is_set() else 0.0, lambda: True, run_pass, name="demo_sync"
        )
    )
    try:
        await asyncio.wait_for(stored.wait(), timeout=30)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (await db.get_loop_heartbeats())["demo_sync"]["passes"] == 1


async def test_a_registered_task_that_died_is_named_with_its_exception(monkeypatch):
    monkeypatch.setattr(poller_health, "_TASKS", {})

    async def dies():
        raise RuntimeError("boom")

    async def runs():
        await asyncio.sleep(3600)

    dead = asyncio.create_task(dies(), name="dead_loop")
    alive = asyncio.create_task(runs(), name="alive_loop")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    try:
        poller_health.register_tasks([dead, alive])
        rows = {r["name"]: r for r in poller_health.loops_view({"other_loop": {"passes": 3}})}
    finally:
        alive.cancel()
    assert rows["dead_loop"]["task"] == "died" and rows["dead_loop"]["died_with"] == "RuntimeError"
    assert rows["alive_loop"]["task"] == "running"
    # Reported by another process: no task here.
    assert rows["other_loop"]["task"] == "unknown" and rows["other_loop"]["passes"] == 3


async def test_a_task_and_its_heartbeat_are_one_row(monkeypatch):
    """A loop's task (named after its function) and the heartbeat it reports
    under (a short name) are one row: this process's own passes are never
    shown as another process's."""
    monkeypatch.setattr(poller_health, "_TASKS", {})
    monkeypatch.setattr(poller_health, "_REPORTS_AS", {})
    # Only the rows are under test: a stored heartbeat would leave the task
    # cancelled in the middle of a database write.
    monkeypatch.setattr(poller_health, "record_pass", AsyncMock())
    beats = {"demo_rollup": {"passes": 2}, "demo_learnt": {"passes": 4}, "other_loop": {"passes": 1}}

    async def learns():
        await poller_health.timed_pass("demo_learnt", lambda: asyncio.sleep(0))
        await asyncio.sleep(3600)

    declared = asyncio.create_task(asyncio.sleep(3600), name="_demo_rollup_loop")
    learnt = asyncio.create_task(learns(), name="_demo_learnt_loop")
    try:
        poller_health.register_tasks([declared, learnt], reports_as={"_demo_rollup_loop": "demo_rollup"})
        before = {r["name"] for r in poller_health.loops_view(beats)}
        for _ in range(50):
            if "_demo_learnt_loop" in poller_health._REPORTS_AS:
                break
            await asyncio.sleep(0.01)
        rows = {r["name"]: r for r in poller_health.loops_view(beats)}
    finally:
        declared.cancel()
        learnt.cancel()
        await asyncio.gather(declared, learnt, return_exceptions=True)
    # Declared at registration: one row from the start.
    assert "demo_rollup" not in before
    # Learnt at the first pass.
    assert set(rows) == {"_demo_rollup_loop", "_demo_learnt_loop", "other_loop"}
    assert rows["_demo_rollup_loop"]["task"] == "running" and rows["_demo_rollup_loop"]["passes"] == 2
    assert rows["_demo_learnt_loop"]["task"] == "running" and rows["_demo_learnt_loop"]["passes"] == 4
    assert rows["other_loop"]["task"] == "unknown"


def test_every_loop_that_reports_passes_is_declared_at_start():
    """``lifespan`` declares the heartbeat of each loop that reports its
    passes, so its row is one row before the first pass too."""
    import inspect

    import netcontrol.app as app_module

    source = inspect.getsource(app_module.lifespan)
    for heartbeat in ("LOOP_POLL", "LOOP_WATCHDOG", "LOOP_RETENTION", "LOOP_BASELINE", "LOOP_ESCALATION", "LOOP_SLA"):
        assert heartbeat in source
    assert "_DHCP_SYNC_LOOP_NAME" in source
    assert "_IPAM_SYNC_LOOP_NAME" in source and "ipam_snapshot_loop_name" in source


# ── The poll loop behind alert ───────────────────────────────────────────────


@pytest.fixture
def behind(monkeypatch):
    """Monitoring on, a 300 s interval, alert after 3 intervals, and this
    process started an hour ago."""
    now = time.time()
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "poll_behind_after_intervals", 3)
    monkeypatch.setattr(poller_health, "_STARTED_AT", now - 3600)
    monkeypatch.setattr(poller_health, "_planned_sleep", 0.0)
    return now


async def _open_alerts() -> list[dict]:
    return await db.list_open_monitoring_alerts_by_metric([poller_health.METRIC], include_held=True)


async def test_the_poll_loop_behind_raises_one_alert_about_plexus_and_a_sweep_resolves_it(behind):
    assert await poller_health.evaluate_poll_loop(behind) == 1
    assert await poller_health.evaluate_poll_loop(behind + 60) == 0
    (alert,) = await _open_alerts()
    assert alert["host_id"] is None
    row = await db.get_monitoring_alert(alert["id"])
    assert row["subject_kind"] == "system" and row["severity"] == "critical"
    assert "not finished a sweep since Plexus started" in row["message"]
    view = await poller_health.snapshot(behind)
    assert view["poll_loop"]["behind"] is True and view["poll_loop"]["alert_id"] == alert["id"]

    await poller_health.record_pass(poller_health.LOOP_POLL, 1.0)
    assert await poller_health.evaluate_poll_loop() == 0
    assert await _open_alerts() == []


async def test_a_recent_sweep_or_a_fresh_start_is_not_behind(behind, monkeypatch):
    await poller_health.record_pass(poller_health.LOOP_POLL, 1.0)
    assert await poller_health.evaluate_poll_loop() == 0
    # No sweep stored at all, but this process started a minute ago.
    conn = await db.get_db()
    try:
        await conn.execute("DELETE FROM loop_heartbeats")
        await conn.commit()
    finally:
        await conn.close()
    monkeypatch.setattr(poller_health, "_STARTED_AT", time.time() - 60)
    assert await poller_health.evaluate_poll_loop() == 0
    assert await _open_alerts() == []


async def test_a_longer_planned_sleep_widens_the_limit(behind, monkeypatch):
    # Every host on a 3600 s override: the loop sleeps far past 3 x 300 s.
    monkeypatch.setattr(poller_health, "_planned_sleep", 3600.0)
    assert await poller_health.evaluate_poll_loop(behind) == 0


async def test_turning_polling_off_resolves_the_alert(behind, monkeypatch):
    assert await poller_health.evaluate_poll_loop(behind) == 1
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    assert await poller_health.evaluate_poll_loop(behind) == 0
    assert await _open_alerts() == []


async def test_a_global_suppression_holds_the_alert_back(behind, monkeypatch):
    async def suppressions():
        return [{"host_id": None, "group_id": None, "metric": ""}]

    monkeypatch.setattr(poller_health.db, "get_active_alert_suppressions", suppressions)
    assert await poller_health.evaluate_poll_loop(behind) == 0
    assert await _open_alerts() == []


def test_the_alert_has_what_to_check():
    key = alert_guidance.guidance_key(poller_health.ALERT_TYPE, poller_health.METRIC)
    assert key == "type:poller_behind"
    assert "System health" in " ".join(alert_guidance.entry_of(key)["checks"])


def test_the_setting_is_bounded():
    sanitize = state._sanitize_monitoring_config
    assert sanitize({})["poll_behind_after_intervals"] == 3
    assert sanitize({"poll_behind_after_intervals": 1})["poll_behind_after_intervals"] == 2
    assert sanitize({"poll_behind_after_intervals": 99})["poll_behind_after_intervals"] == 20


# ── API ──────────────────────────────────────────────────────────────────────


def test_admins_read_the_system_health_view_and_others_do_not(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    resp = admin.get("/api/admin/system-health")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"poll_loop", "sweeps", "loops", "receivers", "queues"}
    assert {"syslog", "trap", "events", "flow"} <= set(body["receivers"])
    names = {row["name"] for row in body["loops"]}
    # Every loop the app started is listed, the watchdog among them.
    assert {"_monitoring_poll_loop", "poller_watchdog_loop"} <= names
    assert user_client(admin, "health-reader").get("/api/admin/system-health").status_code == 403
