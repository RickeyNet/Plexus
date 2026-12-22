"""Two app servers on one database (an active and a standby): each monitoring
loop claims its pass or its hosts in the database, so the second server adds
no polls, transitions, escalations or rollups, and takes over when the first
stops. A "server" here is a fresh copy of the poll loop's in-memory state
(schedule, running polls, backoff) on the shared test database."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import netcontrol.routes.metrics_engine as metrics_engine
import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import poll_schedule, schedule_wake
from netcontrol.poll_schedule import PollSchedule

import pg_raw

INTERVAL = 300
NOW = 1_800_000_000.0


async def _hosts(count: int) -> list[int]:
    group = await db.create_group("site-standby")
    return [await db.add_host(group, f"edge-{n}", f"192.0.2.{10 + n}", address_confirmed=True) for n in range(count)]


# ── The poll claim itself ────────────────────────────────────────────────────


async def test_two_servers_claiming_together_get_each_host_once():
    hosts = await _hosts(6)
    gaps = {h: 290.0 for h in hosts}
    first, second = await asyncio.gather(db.claim_poll_hosts(gaps, NOW), db.claim_poll_hosts(gaps, NOW))
    assert first.isdisjoint(second) and first | second == set(hosts)

    # Inside the gap nobody gets them again; after it, the next one does.
    assert await db.claim_poll_hosts(gaps, NOW + 289) == set()
    assert await db.claim_poll_hosts(gaps, NOW + 290) == set(hosts)
    # A manual poll claims them whoever holds them.
    assert await db.claim_poll_hosts(gaps, NOW + 291, force=True) == set(hosts)


async def test_a_host_not_in_the_inventory_is_never_claimed():
    (host,) = await _hosts(1)
    assert await db.claim_poll_hosts({host: 60.0, 999_999: 60.0}, NOW) == {host}
    await db.remove_host(host)
    assert await pg_raw.fetchval("SELECT COUNT(*) FROM monitoring_poll_claims") == 0


def test_the_claim_gap_leaves_room_for_an_early_pass():
    assert schedule_wake.claim_gap(3600) == 3540
    assert schedule_wake.claim_gap(300, 10) == 290
    assert schedule_wake.claim_gap(60) == 30  # never under half the interval
    assert schedule_wake.claim_gap(0) == 0


# ── The poll sweep on two servers ────────────────────────────────────────────


@pytest.fixture
def servers(monkeypatch):
    """Sweeps of server "a" or "b": each with its own in-memory state, the
    clock at ``clock["now"]``, polls recorded per server."""
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", INTERVAL)
    # From the real time: the stored polls are dated by the database's clock.
    clock = {"now": monitoring.time.time()}
    monkeypatch.setattr(monitoring.time, "time", lambda: clock["now"])
    polled: dict[str, list[int]] = {"a": [], "b": []}
    memory = {
        name: {"SCHEDULE": PollSchedule(), "_HOST_POLLS_RUNNING": {}, "_POLL_BACKOFF": {}, "_CLI_POLL_STATE": {}}
        for name in polled
    }
    current = {"server": "a"}

    async def collect(host, cred, snmp_cfg):
        polled[current["server"]].append(int(host["id"]))
        # A whole poll result: one that read nothing (a "down" transition).
        return monitoring.failed_poll_result(int(host["id"]), "no reply")

    async def no_stored_times():
        # A standby that never saw a poll: every host is due to it.
        return {}

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", collect)
    monkeypatch.setattr(monitoring.db, "get_last_poll_times", no_stored_times)

    async def sweep(server: str) -> dict:
        current["server"] = server
        state_of = memory[server]
        monkeypatch.setattr(poll_schedule, "SCHEDULE", state_of["SCHEDULE"])
        for name in ("_HOST_POLLS_RUNNING", "_POLL_BACKOFF", "_CLI_POLL_STATE"):
            monkeypatch.setattr(monitoring, name, state_of[name])
        return await monitoring._run_monitoring_poll_once()

    return sweep, polled, clock


async def _count(table: str, host_ids: list[int]) -> int:
    """Rows of ``table`` the polls of ``host_ids`` wrote."""
    return await pg_raw.fetchval(
        f"SELECT COUNT(*) FROM {table} WHERE host_id = ANY($1::int[])"  # noqa: S608 - fixed table names
        + (" AND poll_id IS NOT NULL" if table == "availability_transitions" else ""),
        host_ids,
    )


async def test_a_standby_adds_no_polls_and_takes_over_when_the_active_stops(servers):
    sweep, polled, clock = servers
    hosts = await _hosts(3)

    active = await sweep("a")
    standby = await sweep("b")
    assert sorted(polled["a"]) == hosts and polled["b"] == []
    assert active["hosts_polled"] == 3 and active["claimed_elsewhere"] == 0
    assert standby["hosts_polled"] == 0 and standby["claimed_elsewhere"] == 3
    # One set of rows: a poll and a transition per host.
    assert await _count("monitoring_polls", hosts) == 3
    assert await _count("availability_transitions", hosts) == 3

    # The next interval: the active polls again, the standby still adds nothing.
    clock["now"] += INTERVAL
    await sweep("a")
    await sweep("b")
    assert len(polled["a"]) == 6 and polled["b"] == []
    assert await _count("monitoring_polls", hosts) == 6
    assert await _count("availability_transitions", hosts) == 3

    # The active stops: at the standby's next sweep past the claim, it polls them.
    clock["now"] += INTERVAL
    taken = await sweep("b")
    assert sorted(polled["b"]) == hosts and taken["claimed_elsewhere"] == 0
    assert await _count("monitoring_polls", hosts) == 9


async def test_a_standby_leaves_the_fleet_checks_to_the_active(servers, monkeypatch):
    sweep, _polled, _clock = servers
    await _hosts(2)
    checked: list[bool] = []

    async def fleet_checks(central, suppressions, *, full):
        checked.append(full)
        return 0

    monkeypatch.setattr(monitoring, "_run_fleet_checks", fleet_checks)
    await sweep("a")
    await sweep("b")
    assert checked == [True]


# ── Loops that claim their pass ──────────────────────────────────────────────


async def _twice(pass_fn, counted: list) -> list:
    """Run ``pass_fn`` on two servers at once; returns their results."""
    results = await asyncio.gather(pass_fn(), pass_fn())
    return [results, len(counted)]


async def test_two_sla_loops_run_one_pass(monkeypatch):
    calls: list[int] = []

    async def cycle(now=None):
        calls.append(1)
        return {"evaluated": 0}

    monkeypatch.setattr(monitoring, "run_sla_cycle", cycle)
    results, count = await _twice(monitoring._claimed_sla_pass, calls)
    assert count == 1 and results.count(None) == 1


async def test_two_baseline_loops_run_one_pass(monkeypatch):
    import netcontrol.routes.baseline_alerting as baseline_alerting

    calls: list[int] = []

    async def cycle():
        calls.append(1)

    monkeypatch.setattr(baseline_alerting, "run_baseline_computation_cycle", cycle)
    results, count = await _twice(monitoring._claimed_baseline_pass, calls)
    assert count == 1 and sorted(results) == [False, True]


async def test_two_retention_loops_run_one_pass(monkeypatch):
    calls: list[int] = []

    async def cleanup():
        calls.append(1)
        return []

    monkeypatch.setattr(monitoring, "run_retention_cleanup", cleanup)
    _results, count = await _twice(monitoring._claimed_retention_pass, calls)
    assert count == 1


async def test_two_escalation_loops_escalate_an_alert_once(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_after_minutes", 30)
    (host,) = await _hosts(1)
    alert_id = await db.create_monitoring_alert(
        host_id=host,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="CPU 95% on edge-0",
        severity="warning",
        dedup_key=f"cpu:{host}",
    )
    await pg_raw.execute("UPDATE monitoring_alerts SET created_at = '2026-01-01 00:00:00' WHERE id = $1", alert_id)
    passes: list[int] = []
    real = monitoring._run_alert_escalation

    async def counted():
        passes.append(1)
        return await real()

    monkeypatch.setattr(monitoring, "_run_alert_escalation", counted)
    results, count = await _twice(monitoring._claimed_escalation_pass, passes)
    assert count == 1 and sorted(results) == [0, 1]
    (row,) = await pg_raw.fetch("SELECT severity, escalation_count FROM monitoring_alerts WHERE id = $1", alert_id)
    assert (row["severity"], row["escalation_count"]) == ("critical", 1)


async def test_two_downsampling_loops_run_each_pass_once(monkeypatch):
    calls: dict[str, int] = {"hourly": 0, "daily": 0, "retention": 0, "minute": 0}

    def counter(name, value):
        async def run(*_args, **_kwargs):
            calls[name] += 1
            return value

        return run

    monkeypatch.setattr(metrics_engine, "run_hourly_rollup", counter("hourly", 0))
    monkeypatch.setattr(metrics_engine, "run_daily_rollup", counter("daily", 0))
    monkeypatch.setattr(metrics_engine, "run_retention_cleanup", counter("retention", {}))
    monkeypatch.setattr(metrics_engine, "_downsampling_minute", counter("minute", None))
    now = datetime(2026, 12, 13, 0, 5, tzinfo=UTC)
    started = now - timedelta(days=1)
    marks = [metrics_engine.new_downsampling_marks(started), metrics_engine.new_downsampling_marks(started)]
    ran = await asyncio.gather(*(metrics_engine.downsampling_pass(now, m) for m in marks))
    assert calls == {"hourly": 1, "daily": 1, "retention": 1, "minute": 1}
    assert sorted(ran[0] + ran[1]) == ["daily", "hourly", "minute", "retention"]
    # Both servers count the hour as done, so neither repeats it.
    assert marks[0]["hourly"] == marks[1]["hourly"] == now.replace(minute=0)
