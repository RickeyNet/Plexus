"""A poll that did not happen is seen (``netcontrol.poll_staleness`` and the
failed-poll rows of ``netcontrol.routes.monitoring``).

Covers, with invented data:
  * a poll that times out or raises stores a failed poll row (its error
    text, never the exception's own text), which reports the host down
    after ``host_down_after_polls`` and counts in its SLA uptime
  * a poll the failure backoff skips stores a failed row too
  * a remote poller sends its failed and skipped polls as failed results
  * the not polled check: the overdue decision (own interval, first seen
    by this process), one alert, its health reason, kept while the newest
    poll fails, resolved by a good poll, by the host leaving the central
    poll and by polling turned off; a suppressed host raises nothing
  * the sweep flags only the hosts this server polls: not a host in mode
    ``off``, not a remote poller's host
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import netcontrol.remote_poller as rp
import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import host_health, poll_schedule, poll_staleness

from test_remote_pollers import agent  # noqa: F401 - the fixture is used by name


@pytest.fixture
def fleet(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    monkeypatch.setitem(state.MONITORING_CONFIG, "not_polled_after_intervals", 3)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_enabled", False)
    monkeypatch.setattr(poll_schedule, "SCHEDULE", poll_schedule.PollSchedule())
    monkeypatch.setattr(monitoring, "_POLL_BACKOFF", {})
    monkeypatch.setattr(monitoring, "_HOST_POLLS_RUNNING", {})
    monkeypatch.setattr(poll_staleness, "_FIRST_SEEN", {})


async def _host(group_id: int, name: str, last_octet: int) -> int:
    return await db.add_host(group_id, name, f"192.0.2.{last_octet}", address_confirmed=True)


async def _polls(host_id: int) -> list[dict]:
    return await db.get_monitoring_poll_history(host_id, limit=20)


async def _open(metric: str) -> dict[int, dict]:
    return {
        int(a["host_id"]): a
        for a in await db.get_monitoring_alerts(acknowledged=False)
        if a["metric"] == metric and a.get("host_id") is not None
    }


# ── Failed polls are stored ──────────────────────────────────────────────────


async def test_a_timed_out_or_failed_poll_is_stored_and_reports_the_host_down(fleet, monkeypatch):
    group = await db.create_group("stale-core")
    hung = await _host(group, "core-hung-01", 51)
    broken = await _host(group, "core-broken-01", 52)
    monkeypatch.setitem(state.MONITORING_CONFIG, "per_host_timeout_seconds", 0.05)

    async def poll(host, cred, snmp_cfg):
        if int(host["id"]) == hung:
            await asyncio.sleep(5)
        raise RuntimeError("device said: community invented-secret refused")

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", poll)
    for _ in range(2):
        result = await monitoring._run_monitoring_poll_once(force=True)
        assert result["errors"] == 2

    hung_polls, broken_polls = await _polls(hung), await _polls(broken)
    assert [p["poll_status"] for p in hung_polls] == ["error", "error"]
    assert hung_polls[0]["poll_error"].startswith("Poll timed out (poll exceeded")
    assert [p["poll_status"] for p in broken_polls] == ["error", "error"]
    assert broken_polls[0]["poll_error"] == "Poll failed (RuntimeError); see the server log"
    assert "invented-secret" not in broken_polls[0]["poll_error"]

    # Down after host_down_after_polls failed polls: alerted and in the SLA.
    down = {int(r["host_id"]): r for r in await db.get_down_host_states(2)}
    assert down[hung]["failed_polls"] == 2 and down[broken]["failed_polls"] == 2
    assert {hung, broken} <= set(await _open("host_down")) | set(await _open("host_unreachable"))
    # Down since the first failed poll: a minute later the SLA uptime of that
    # minute is 0 (the time before it is unknown, left out).
    sla = (await db.get_sla_host_metrics(1, now=datetime.now(UTC) + timedelta(minutes=1)))["hosts"]
    assert sla[hung]["total_polls"] == 2 and sla[hung]["uptime_pct"] == 0.0


async def test_a_poll_the_backoff_skips_stores_a_failed_poll(fleet, monkeypatch):
    group = await db.create_group("stale-backoff")
    host = await _host(group, "edge-backoff-01", 53)

    async def poll(host, cred, snmp_cfg):  # pragma: no cover - never polled
        raise AssertionError("a backed-off host is not polled")

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", poll)
    monitoring._POLL_BACKOFF[host] = [3, 2]
    result = await monitoring._run_monitoring_poll_once()
    assert result["backed_off"] == 1
    (row,) = await _polls(host)
    assert row["poll_status"] == "error"
    assert row["poll_error"] == "Not polled: its last 3 polls failed; it is tried again in 2 intervals"


async def test_a_remote_poller_sends_its_failed_and_skipped_polls(agent, monkeypatch):  # noqa: F811
    async def broken(host, cred, snmp_cfg):
        raise TimeoutError("poll exceeded 30s")

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", broken)
    await agent.cycle()
    entries, report = agent.central.posts[-1]
    assert sorted(e["host_id"] for e in entries) == [1, 2] and report["counts"]["poll_errors"] == 2
    assert {e["result"]["poll_status"] for e in entries} == {"error"}
    assert entries[0]["result"]["poll_error"].startswith("Poll timed out")

    monitoring._POLL_BACKOFF[1] = [2, 1]
    agent.advance(61)
    await agent.cycle()
    entries, _report = agent.central.posts[-1]
    (skipped,) = [e for e in entries if e["host_id"] == 1]
    assert skipped["result"]["poll_error"].startswith("Not polled: its last 2 polls failed")


# ── The not polled check ─────────────────────────────────────────────────────


def test_a_host_is_overdue_after_its_own_intervals_from_its_poll_or_first_sight(monkeypatch):
    monkeypatch.setattr(poll_staleness, "_FIRST_SEEN", {})
    now = 1_000_000.0
    old = datetime.fromtimestamp(now - 10_000, UTC)
    intervals = {1: 300.0, 2: 3600.0, 3: 300.0}
    # First sight: counted from now, whatever the stored poll says.
    assert poll_staleness.overdue(intervals, {1: old, 2: old}, now, 3) == {}
    assert poll_staleness.overdue(intervals, {1: old, 2: old}, now + 900, 3) == {}
    found = poll_staleness.overdue(intervals, {1: old, 2: old}, now + 901, 3)
    # Host 2 is on an hour; host 3 was never polled.
    assert found == {1: old, 3: None}
    # A recent poll: not overdue. A host no longer a target is forgotten.
    recent = datetime.fromtimestamp(now + 800, UTC)
    assert poll_staleness.overdue({1: 300.0}, {1: recent}, now + 901, 3) == {}
    assert set(poll_staleness._FIRST_SEEN) == {1}


def test_the_setting_is_bounded(monkeypatch):
    for raw, expected in ((1, 2), (3, 3), (500, 50), ("junk", 3)):
        monkeypatch.setitem(state.MONITORING_CONFIG, "not_polled_after_intervals", raw)
        assert poll_staleness.after_intervals() == expected
    assert state._sanitize_monitoring_config({"not_polled_after_intervals": 99})["not_polled_after_intervals"] == 50
    assert state._sanitize_monitoring_config({})["not_polled_after_intervals"] == 3


async def test_one_alert_and_reason_kept_while_failing_resolved_by_a_good_poll(fleet):
    group = await db.create_group("stale-branch")
    host = await _host(group, "branch-sw-01", 54)
    row = {"id": host, "hostname": "branch-sw-01", "group_id": group}
    old = datetime(2026, 1, 5, 8, 30, tzinfo=UTC)
    now = old.timestamp() + 86_400
    intervals = {host: 300.0}

    async def run(last, at, hosts=(row,), suppressions=()):
        return await poll_staleness.evaluate(
            list(hosts), intervals, last, list(suppressions), monitoring._suppression_active_local, at
        )

    assert await run({host: (old, "ok")}, now) == 0
    assert await run({host: (old, "ok")}, now + 901) == 1
    alert = (await _open("not_polled"))[host]
    assert alert["severity"] == "warning"
    assert alert["message"] == "Not polled since 2026-01-05 08:30 UTC (expected every 300 s; flagged after 3 intervals)"
    # Once: the same state writes nothing again.
    assert await run({host: (old, "ok")}, now + 1200) == 0
    assert len(await _open("not_polled")) == 1

    # The host health carries it as a reason.
    health = (await host_health.health_for_hosts([{"host_id": host, "group_id": group}], None))[host]
    assert any(r["message"].startswith("Not polled since") for r in health["reasons"])
    assert health["state"] == "warning"

    # Polled again but failing: it is down, the alert stays until a good poll.
    fresh = datetime.fromtimestamp(now + 1300, UTC)
    await run({host: (fresh, "error")}, now + 1310)
    assert host in await _open("not_polled")
    await run({host: (fresh, "ok")}, now + 1320)
    assert host not in await _open("not_polled")


async def test_time_not_polled_is_unknown_in_the_uptime_and_keeps_a_down_host_down(fleet):
    group = await db.create_group("stale-unknown")
    up_host = await _host(group, "unknown-up-01", 58)
    down_host = await _host(group, "unknown-down-01", 59)
    rows = [{"id": h, "hostname": f"h{h}", "group_id": group} for h in (up_host, down_host)]
    start = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)
    await db.record_availability_transitions_batch(
        [(up_host, "host", "", "unknown", "up", None)], transition_at="2026-03-01 00:00:00"
    )
    await db.record_availability_transitions_batch(
        [(down_host, "host", "", "unknown", "down", None)], transition_at="2026-03-01 00:00:00"
    )
    # Last polled at 06:00 (every 300 s); flagged at 12:00.
    last = start + timedelta(hours=6)
    intervals = {up_host: 300.0, down_host: 300.0}
    polls = {up_host: (last, "ok"), down_host: (last, "error")}
    at = (start + timedelta(hours=12)).timestamp()
    poll_staleness._FIRST_SEEN.update({up_host: 0.0, down_host: 0.0})
    await poll_staleness.evaluate(rows, intervals, polls, [], monitoring._suppression_active_local, at)
    # Recorded once: a second sweep adds nothing.
    await poll_staleness.evaluate(rows, intervals, polls, [], monitoring._suppression_active_local, at + 300)
    changes = await db.get_availability_transitions(host_id=up_host, entity_type="host")
    assert [(c["new_state"], c["transition_at"][:19]) for c in changes] == [
        ("unknown", "2026-03-01 06:05:00"),
        ("up", "2026-03-01 00:00:00"),
    ]

    # Up 6 h 5 min, then unknown: left out of the uptime, shown on its own.
    uptime = await db.get_host_uptime("2026-03-01 00:00:00", "2026-03-02 00:00:00", [up_host, down_host])
    assert uptime[up_host]["uptime_pct"] == 100.0
    assert uptime[up_host]["unknown_seconds"] == (24 * 3600) - (6 * 3600 + 300)
    assert uptime[up_host]["state"] == "unknown"
    assert uptime[down_host]["uptime_pct"] == 0.0

    # A down host the poller stopped reaching is still down (reachability).
    assert down_host in {int(r["host_id"]) for r in await db.get_down_host_states(1)}
    assert up_host not in {int(r["host_id"]) for r in await db.get_down_host_states(1)}
    states = {
        h["host_id"]: h["current_state"]
        for h in (await db.get_availability_summary(group, 1, now=start + timedelta(days=1)))["hosts"]
    }
    assert states == {up_host: "unknown", down_host: "down"}

    # Its next poll records the change back from unknown.
    await monitoring._track_availability_from_poll({"host_id": up_host, "poll_status": "ok"}, None)
    assert (await db.get_last_availability_states(up_host, "host"))[""] == "up"


def test_unknown_since_is_one_interval_after_the_last_poll():
    last = datetime(2026, 3, 1, 6, 0, tzinfo=UTC)
    assert poll_staleness.unknown_since(last, 300.0, last.timestamp() + 3600) == "2026-03-01 06:05:00"
    # Never later than now; now for a host never polled.
    assert poll_staleness.unknown_since(last, 300.0, last.timestamp() + 60) == "2026-03-01 06:01:00"
    assert poll_staleness.unknown_since(None, 300.0, last.timestamp()) == "2026-03-01 06:00:00"


async def test_the_alert_resolves_when_the_host_leaves_the_poll_or_polling_is_off(fleet, monkeypatch):
    group = await db.create_group("stale-leave")
    host = await _host(group, "leave-rtr-01", 55)
    row = {"id": host, "hostname": "leave-rtr-01", "group_id": group}
    poll_staleness._FIRST_SEEN[host] = 0.0
    args = ({host: 300.0}, {host: (None, "")}, [], monitoring._suppression_active_local, 10_000.0)
    assert await poll_staleness.evaluate([row], *args) == 1
    assert (await _open("not_polled"))[host]["message"].startswith("Not polled since monitoring started")
    # No longer a central target (mode off, a remote poller, deleted).
    await poll_staleness.evaluate([], {}, {}, [], monitoring._suppression_active_local, 10_000.0)
    assert host not in await _open("not_polled")

    poll_staleness._FIRST_SEEN[host] = 0.0
    assert await poll_staleness.evaluate([row], *args) == 1
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    await monitoring._run_monitoring_poll_once()
    assert host not in await _open("not_polled")


async def test_a_suppressed_host_raises_nothing(fleet):
    group = await db.create_group("stale-quiet")
    host = await _host(group, "quiet-sw-01", 56)
    poll_staleness._FIRST_SEEN[host] = 0.0
    suppression = [{"host_id": host, "group_id": None, "metric": "not_polled"}]
    raised = await poll_staleness.evaluate(
        [{"id": host, "group_id": group}],
        {host: 300.0},
        {},
        suppression,
        monitoring._suppression_active_local,
        10_000.0,
    )
    assert raised == 0 and host not in await _open("not_polled")


async def test_the_sweep_flags_only_the_hosts_this_server_polls(fleet, monkeypatch):
    group = await db.create_group("stale-sweep")
    central = await _host(group, "sweep-central-01", 57)
    off = await _host(group, "sweep-off-01", 58)
    remote_group = await db.create_group("stale-sweep-remote")
    remote = await _host(remote_group, "sweep-remote-01", 59)
    await db.set_hosts_monitoring_mode([off], "off")
    poller_id = await db.create_remote_poller("stale-poller", "", "hash-stale", "plx_poller_stale1")
    await db.set_group_poller(remote_group, poller_id)
    for host_id in (central, off, remote):
        await db.create_monitoring_poll(host_id, poll_status="ok")
        poll_staleness._FIRST_SEEN[host_id] = 0.0

    async def not_due(targets, now, *, prune):
        return [], len(targets)

    monkeypatch.setattr(monitoring, "_due_poll_targets", not_due)
    # An hour on: three intervals of 300 s have passed for every host.
    later = time.time() + 3600
    # This module's clock only: the remote poller stays online.
    monkeypatch.setattr(monitoring, "time", SimpleNamespace(time=lambda: later, monotonic=time.monotonic))
    await monitoring._run_monitoring_poll_once()
    assert set(await _open("not_polled")) == {central}
    assert set(poll_staleness._FIRST_SEEN) == {central}


def test_the_poll_failure_text_names_a_timeout_and_hides_an_error():
    assert monitoring.poll_failure_text(TimeoutError("poll exceeded 90s")) == "Poll timed out (poll exceeded 90s)"
    assert monitoring.poll_failure_text(OSError("token=abc")) == "Poll failed (OSError); see the server log"
    failed = monitoring.failed_poll_result(7, "x" * 600)
    assert failed["poll_status"] == "error" and len(failed["poll_error"]) == 500
    assert failed["cpu_percent"] is None and failed["if_details"] == []
    assert monitoring._metric_read_from_poll(failed, "cpu") is None
