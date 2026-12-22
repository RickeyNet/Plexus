"""Tests for per-group and per-host monitoring poll intervals
(``netcontrol.poll_schedule``, migration 0156).

Covers:
  * effective interval - host override, group override, global, the floor
                         clamp of a stored value under a raised floor
  * due decision       - never polled, not yet due, due, the restart seed,
                         a manual poll resetting the due time
  * scheduler          - a scheduled sweep polls only the due hosts and
                         marks them; a backoff skip counts the host's own
                         polls; a manual poll ignores the schedule; with no
                         override every host is polled each sweep; the wake
                         interval; the CLI cadence follows the host interval
  * API                - group and host create/update validate against the
                         floor and the upper bound, null clears, an unchanged
                         stored value under a raised floor is kept; the
                         monitoring settings refuse an interval under the
                         floor; the Devices list shows interval and source
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import poll_schedule
from netcontrol.poll_schedule import (
    PollSchedule,
    due_host_ids,
    effective_interval,
    is_due,
    seconds_to_next_due,
    sleep_before_sweep,
    wake_interval,
)

from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name

# ── Effective interval ───────────────────────────────────────────────────────


def test_the_host_override_wins_then_the_group_then_the_global():
    assert effective_interval(120, 600, 300, 60) == (120, "host")
    assert effective_interval(None, 600, 300, 60) == (600, "group")
    assert effective_interval(None, None, 300, 60) == (300, "global")
    # 0 or junk is no override.
    assert effective_interval(0, "x", 300, 60) == (300, "global")


def test_a_stored_override_under_a_raised_floor_is_clamped_at_poll_time():
    assert effective_interval(60, None, 300, 120) == (120, "host")
    assert effective_interval(None, 45, 300, 120) == (120, "group")
    assert effective_interval(None, None, 10**9, 60) == (poll_schedule.MAX_INTERVAL_SECONDS, "global")
    # The floor itself never goes below the hard bound.
    assert effective_interval(5, None, 300, 1) == (poll_schedule.HARD_MIN_INTERVAL_SECONDS, "host")


def test_validate_override():
    assert poll_schedule.validate_override(None, 60) is None
    assert poll_schedule.validate_override("", 60) is None
    assert poll_schedule.validate_override(3600, 60) == 3600
    with pytest.raises(ValueError, match="at least 60 seconds"):
        poll_schedule.validate_override(59, 60)
    with pytest.raises(ValueError, match="at most 86400"):
        poll_schedule.validate_override(86401, 60)
    with pytest.raises(ValueError, match="whole number"):
        poll_schedule.validate_override(90.5, 60)
    with pytest.raises(ValueError, match="whole number"):
        poll_schedule.validate_override(True, 60)


def test_floor_of_the_settings():
    assert poll_schedule.floor_of({}) == 60
    assert poll_schedule.floor_of({"min_interval_seconds": 120}) == 120
    assert poll_schedule.floor_of({"min_interval_seconds": 5}) == poll_schedule.HARD_MIN_INTERVAL_SECONDS


def test_the_settings_keep_the_floor_and_the_global_interval_above_it():
    sanitize = state._sanitize_monitoring_config
    assert sanitize(None)["min_interval_seconds"] == 60
    assert sanitize({})["interval_seconds"] == 300
    assert sanitize({"min_interval_seconds": 1})["min_interval_seconds"] == poll_schedule.HARD_MIN_INTERVAL_SECONDS
    assert sanitize({"interval_seconds": 30})["interval_seconds"] == 60
    assert sanitize({"min_interval_seconds": 30, "interval_seconds": 30})["interval_seconds"] == 30
    assert sanitize({"min_interval_seconds": 600, "interval_seconds": 300})["interval_seconds"] == 600


# ── Due decision ─────────────────────────────────────────────────────────────


def test_saved_state_freshness_allows_a_little_clock_skew():
    fresh = poll_schedule.saved_state_fresh
    window = poll_schedule.FRESH_POLLS * 300
    assert fresh(0.0, 300, 60) and fresh(window, 300, 60)
    assert not fresh(window + 1, 300, 60)
    # Saved "just now" by a wall clock a hair ahead of this one: still fresh.
    assert fresh(-1e-6, 300) and fresh(-poll_schedule.CLOCK_SKEW_SECONDS, 300)
    assert not fresh(-poll_schedule.CLOCK_SKEW_SECONDS - 1, 300)


def test_due_decision():
    assert is_due(None, 300, 1000.0)
    assert not is_due(900.0, 300, 1000.0)
    assert is_due(700.0, 300, 1000.0)
    # Within the slack of the stored clock.
    assert is_due(701.0, 300, 1000.0)
    intervals = {1: 60.0, 2: 3600.0, 3: 300.0, 4: 300.0}
    last = {1: 900.0, 2: 900.0, 3: 650.0}
    assert due_host_ids(intervals, last, 1000.0) == [1, 3, 4]


def test_the_wake_interval_is_the_shortest_in_use():
    assert wake_interval(300, [], 60) == 300
    assert wake_interval(300, [3600], 60) == 300
    assert wake_interval(300, [120, 3600], 60) == 120
    # An override under a raised floor wakes at the floor.
    assert wake_interval(300, [45], 90) == 90


def test_the_restart_seed_keeps_a_fragile_device_waiting():
    schedule = PollSchedule()
    now = 10_000.0
    stored = {
        1: datetime.fromtimestamp(now - 300, UTC),  # 1 h host polled 5 min before the restart
        2: datetime.fromtimestamp(now - 4000, UTC),  # overdue
        3: None,
        4: datetime.fromtimestamp(now + 50, UTC),  # the database clock ahead: counts as now
    }
    schedule.seed(stored, now)
    assert schedule.seeded
    assert schedule.last_polled[4] == now
    intervals = {1: 3600.0, 2: 3600.0, 3: 3600.0, 4: 60.0}
    assert due_host_ids(intervals, schedule.last_polled, now) == [2, 3]
    assert due_host_ids(intervals, schedule.last_polled, now + 3300) == [1, 2, 3, 4]


def test_a_manual_poll_resets_the_due_time_and_the_seed_keeps_it():
    schedule = PollSchedule()
    schedule.mark([7], 5000.0)
    schedule.seed({7: datetime.fromtimestamp(4000.0, UTC)}, 5100.0)
    assert schedule.last_polled[7] == 5000.0
    assert not is_due(schedule.last_polled[7], 300, 5200.0)
    schedule.forget([8])
    assert schedule.last_polled == {}


# ── Scheduler ────────────────────────────────────────────────────────────────


def _host(host_id: int, interval: int | None = None, group_interval: int | None = None) -> dict:
    return {
        "id": host_id,
        "hostname": f"sw{host_id}",
        "ip_address": f"192.0.2.{host_id}",
        "poll_interval_seconds": interval,
        "group_interval": group_interval,
    }


@pytest.fixture
def sweep(monkeypatch):
    """A fleet whose polls are recorded; the schedule starts empty and is
    not seeded from the database (``seed``: the stored poll times)."""
    fleet: list[dict] = []
    polled: list[int] = []
    stored: dict[int, str] = {}

    async def targets():
        out = []
        floor = poll_schedule.floor_of(state.MONITORING_CONFIG)
        for h in fleet:
            host = dict(h)
            host[monitoring._EFFECTIVE_INTERVAL_KEY], host[monitoring._INTERVAL_SOURCE_KEY] = effective_interval(
                h["poll_interval_seconds"], h["group_interval"], state.MONITORING_CONFIG["interval_seconds"], floor
            )
            out.append((host, None, {}))
        return out

    async def poll(h, cred, snmp_cfg):
        polled.append(h["id"])
        return {"poll_status": "ok"}

    async def store(*_args, **_kwargs):
        return 0

    async def nothing(*_args, **_kwargs):
        return None

    async def empty(*_args, **_kwargs):
        return []

    async def zero(*_args, **_kwargs):
        return 0

    async def last_times():
        return dict(stored)

    async def claim_all(gaps, now, *, force=False):
        # A fleet of hosts not in the database: this server claims them all.
        return set(gaps)

    monkeypatch.setattr(poll_schedule, "SCHEDULE", PollSchedule())
    monkeypatch.setattr(monitoring, "_HOST_POLLS_RUNNING", {})
    monkeypatch.setattr(monitoring, "_POLL_BACKOFF", {})
    monkeypatch.setattr(monitoring, "_build_poll_targets", targets)
    monkeypatch.setattr(monitoring, "_awaiting_confirmation_hosts", empty)
    monkeypatch.setattr(monitoring, "_poll_host_monitoring", poll)
    monkeypatch.setattr(monitoring, "_process_poll_result", store)
    monkeypatch.setattr(monitoring, "_evaluate_host_reachability", zero)
    monkeypatch.setattr(monitoring, "_resolve_expired_poll_events", nothing)
    monkeypatch.setattr(monitoring.db, "get_alert_rules", empty)
    monkeypatch.setattr(monitoring.db, "get_active_alert_suppressions", empty)
    monkeypatch.setattr(monitoring.db, "get_last_poll_times", last_times)
    monkeypatch.setattr(monitoring.db, "claim_poll_hosts", claim_all)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "min_interval_seconds", 60)
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(monitoring.time, "time", lambda: clock["now"])

    class Sweep:
        def __init__(self):
            self.fleet, self.polled, self.stored, self.clock = fleet, polled, stored, clock

        async def run(self, *, force: bool = False, host_ids=None) -> list[int]:
            self.polled.clear()
            result = await monitoring._run_monitoring_poll_once(force=force, host_ids=host_ids)
            self.result = result
            return sorted(self.polled)

        def advance(self, seconds: float) -> None:
            self.clock["now"] += seconds

    return Sweep()


async def test_with_no_override_every_host_is_polled_each_sweep(sweep):
    sweep.fleet.extend([_host(1), _host(2)])
    assert await sweep.run() == [1, 2]
    # The loop sleeps the interval plus jitter between sweeps.
    sweep.advance(300)
    assert await sweep.run() == [1, 2]
    sweep.advance(301.5)
    assert await sweep.run() == [1, 2]
    assert sweep.result["not_due"] == 0


async def test_a_sweep_polls_only_the_hosts_due_on_their_interval(sweep):
    sweep.fleet.extend([_host(1, interval=60), _host(2, group_interval=600), _host(3)])
    assert await sweep.run() == [1, 2, 3]
    sweep.advance(61)
    assert await sweep.run() == [1]
    assert sweep.result["not_due"] == 2
    sweep.advance(240)  # 301 s since the first sweep
    assert await sweep.run() == [1, 3]
    sweep.advance(300)  # 601 s
    assert await sweep.run() == [1, 2, 3]


async def test_the_restart_seed_comes_from_the_stored_poll_times(sweep):
    sweep.fleet.extend([_host(1, interval=3600), _host(2, interval=3600), _host(3)])
    now = sweep.clock["now"]
    # Stored as the database writes it: naive UTC text.
    sweep.stored[1] = datetime.fromtimestamp(now - 600, UTC).replace(tzinfo=None).isoformat(sep=" ")
    sweep.stored[2] = datetime.fromtimestamp(now - 3700, UTC).replace(tzinfo=None).isoformat(sep=" ")
    sweep.stored[3] = datetime.fromtimestamp(now - 400, UTC).replace(tzinfo=None).isoformat(sep=" ")
    assert await sweep.run() == [2, 3]
    sweep.advance(3000)
    assert await sweep.run() == [1, 3]


async def test_a_manual_poll_ignores_the_schedule_and_resets_the_due_time(sweep):
    sweep.fleet.extend([_host(1, interval=3600), _host(2)])
    assert await sweep.run() == [1, 2]
    sweep.advance(100)
    assert await sweep.run(force=True, host_ids=frozenset({1})) == [1]
    # The next scheduled sweep after the global interval: host 1 waits its hour
    # from the manual poll.
    sweep.advance(250)
    assert await sweep.run() == [2]
    sweep.advance(3360)
    assert await sweep.run() == [1, 2]


async def test_the_backoff_counts_the_hosts_own_polls(sweep, monkeypatch):
    sweep.fleet.extend([_host(1, interval=600)])
    monitoring._POLL_BACKOFF[1] = [2, 1]  # skip one poll
    assert await sweep.run() == []
    assert sweep.result["backed_off"] == 1
    # The fast ticks between do not use up the skip.
    sweep.advance(60)
    assert await sweep.run() == []
    assert sweep.result["backed_off"] == 0 and monitoring._POLL_BACKOFF[1] == [2, 0]
    sweep.advance(541)
    assert await sweep.run() == [1]


async def test_the_wake_interval_reads_the_overrides(monkeypatch):
    async def overrides():
        return [120, 3600]

    monkeypatch.setattr(monitoring.db, "get_poll_interval_overrides", overrides)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "min_interval_seconds", 60)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setattr(monitoring, "_SWEEP_INTERVALS", {})
    # Before the first sweep: the shortest interval in use.
    assert await monitoring._poll_sleep_seconds() == 120

    # After a sweep: until the first host is due, so a host on 120 seconds
    # beside one on 90 is not left to the second sweep after its due time.
    now = 10_000.0
    monkeypatch.setattr(monitoring.time, "time", lambda: now)
    monkeypatch.setattr(monitoring, "_SWEEP_INTERVALS", {1: 120.0, 2: 3600.0})
    monkeypatch.setattr(poll_schedule.SCHEDULE, "last_polled", {1: now - 80, 2: now - 80})
    assert await monitoring._poll_sleep_seconds() == 40
    # Monitoring off: no sweep marks a host, so no short sleeps.
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    assert await monitoring._poll_sleep_seconds() == 120

    async def none():
        return []

    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setattr(monitoring.db, "get_poll_interval_overrides", none)
    assert await monitoring._poll_sleep_seconds() == 300


def test_the_sleep_runs_to_the_first_due_host():
    intervals = {1: 90.0, 2: 120.0}
    # Both polled at 0: the 90 second host is due first.
    assert seconds_to_next_due(intervals, {1: 0.0, 2: 0.0}, 10.0) == 80.0
    # At 90 the first was polled again: the other is due 30 seconds later,
    # not at the next multiple of 90.
    assert seconds_to_next_due(intervals, {1: 90.0, 2: 0.0}, 95.0) == 25.0
    # Overdue or never polled: now. No host: nothing to wait for.
    assert seconds_to_next_due(intervals, {1: 90.0, 2: 0.0}, 500.0) == 0.0
    assert seconds_to_next_due(intervals, {1: 90.0}, 95.0) == 0.0
    assert seconds_to_next_due({}, {}, 95.0) is None

    assert sleep_before_sweep(90, 25.0) == 25.0
    assert sleep_before_sweep(90, None) == 90.0
    # Never longer than the shortest interval, never a busy loop.
    assert sleep_before_sweep(90, 400.0) == 90.0
    assert sleep_before_sweep(90, 0.0) == poll_schedule.MIN_WAKE_SECONDS


def test_the_cli_cadence_follows_the_hosts_interval(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "cli_poll_interval_seconds", 900)
    monkeypatch.setattr(monitoring, "_CLI_POLL_STATE", {7: (1000.0, {})})
    # A host polled hourly reads the CLI part at every poll.
    assert monitoring._cli_poll_due(7, 1000.0 + 3600, 3600.0) is True
    # A host polled every minute: 900 s less half a minute.
    assert monitoring._cli_poll_due(7, 1000.0 + 860, 60.0) is False
    assert monitoring._cli_poll_due(7, 1000.0 + 870, 60.0) is True
    # No interval given: the global one, as before.
    assert monitoring._cli_poll_due(7, 1000.0 + 749, None) is False
    assert monitoring._cli_poll_due(7, 1000.0 + 750, None) is True


# ── Database and API ─────────────────────────────────────────────────────────


def _detail(resp) -> str:
    body = resp.json()
    error = body.get("error") or {}
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("message") or "")
    return str(error.get("message") or detail or "")


def test_group_and_host_intervals_through_the_api(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "min_interval_seconds", 60)

    bad = api.post("/api/inventory", json={"name": "Clinical", "poll_interval_seconds": 30})
    assert bad.status_code == 400 and "at least 60 seconds" in _detail(bad)
    created = api.post("/api/inventory", json={"name": "Clinical", "poll_interval_seconds": 1800})
    assert created.status_code == 201, created.text
    group = created.json()["id"]
    assert api.get(f"/api/inventory/{group}").json()["poll_interval_seconds"] == 1800
    listed = api.get("/api/inventory?include_hosts=true").json()
    assert next(g for g in listed if g["id"] == group)["poll_interval_seconds"] == 1800

    host = {"hostname": "infusion-gw", "ip_address": "192.0.2.41", "device_type": "cisco_ios"}
    too_long = api.post(f"/api/inventory/{group}/hosts", json={**host, "poll_interval_seconds": 90000})
    assert too_long.status_code == 400 and "at most 86400" in _detail(too_long)
    made = api.post(f"/api/inventory/{group}/hosts", json={**host, "poll_interval_seconds": 3600})
    assert made.status_code == 201, made.text
    hid = made.json()["id"]
    one = api.get(f"/api/inventory/{group}").json()
    assert one["hosts"][0]["poll_interval_seconds"] == 3600

    def stored() -> int | None:
        return api.get(f"/api/inventory/{group}").json()["hosts"][0]["poll_interval_seconds"]

    # Left out: unchanged. null: back to the group's.
    assert api.put(f"/api/hosts/{hid}", json={**host, "hostname": "infusion-gw2"}).status_code == 200
    assert stored() == 3600
    assert api.put(f"/api/hosts/{hid}", json={**host, "poll_interval_seconds": None}).status_code == 200
    assert stored() is None

    # A floor raised later: a stored value under it is kept when sent back
    # unchanged (the form re-sends it), a new one under it is refused.
    assert api.put(f"/api/hosts/{hid}", json={**host, "poll_interval_seconds": 90}).status_code == 200
    monkeypatch.setitem(state.MONITORING_CONFIG, "min_interval_seconds", 120)
    assert api.put(f"/api/hosts/{hid}", json={**host, "poll_interval_seconds": 90}).status_code == 200
    assert stored() == 90
    refused = api.put(f"/api/hosts/{hid}", json={**host, "poll_interval_seconds": 100})
    assert refused.status_code == 400 and "at least 120 seconds" in _detail(refused)
    assert stored() == 90
    assert (
        api.put(f"/api/inventory/{group}", json={"name": "Clinical", "poll_interval_seconds": 100}).status_code == 400
    )
    assert (
        api.put(f"/api/inventory/{group}", json={"name": "Clinical", "poll_interval_seconds": None}).status_code == 200
    )
    assert api.get(f"/api/inventory/{group}").json()["poll_interval_seconds"] is None

    # Bulk add checks each entry like a single add.
    bulk = api.post(
        f"/api/inventory/{group}/hosts/bulk",
        json={"hosts": [{"hostname": "pump-1", "ip_address": "192.0.2.42", "poll_interval_seconds": 10}]},
    )
    assert bulk.status_code == 200 and "at least 120 seconds" in bulk.json()["errors"][0]["error"]


def test_the_devices_list_shows_the_interval_and_its_source(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "min_interval_seconds", 120)
    rows = [
        {"host_id": 1, "host_poll_interval_seconds": 90, "group_poll_interval_seconds": 600},
        {"host_id": 2, "host_poll_interval_seconds": None, "group_poll_interval_seconds": 600},
        {"host_id": 3, "host_poll_interval_seconds": None, "group_poll_interval_seconds": None},
    ]
    monitoring._annotate_poll_intervals(rows)
    assert [(r["poll_interval_seconds"], r["poll_interval_source"]) for r in rows] == [
        (120, "host"),
        (600, "group"),
        (300, "global"),
    ]
    assert all("host_poll_interval_seconds" not in r for r in rows)


async def test_the_scheduler_reads_the_overrides_and_the_last_poll_times():
    await db.init_db()
    group = await db.create_group("Core")
    await db.set_group_poll_interval(group, 120)
    first = await db.add_host(group, "core-1", "192.0.2.51")
    second = await db.add_host(group, "core-2", "192.0.2.52")
    await db.set_host_poll_interval(second, 3600)
    assert sorted(await db.get_poll_interval_overrides()) == [120, 3600]
    await db.create_monitoring_poll(host_id=first, poll_status="ok")
    times = await db.get_last_poll_times()
    assert first in times and second not in times
    assert monitoring._parse_db_time(times[first]) is not None
    polls = await db.get_latest_monitoring_polls(limit=None)
    row = next(p for p in polls if p["host_id"] == first)
    assert (row["host_poll_interval_seconds"], row["group_poll_interval_seconds"]) == (None, 120)


def test_the_monitoring_settings_refuse_an_interval_under_the_floor(api, monkeypatch):  # noqa: F811
    config = dict(state.MONITORING_CONFIG)
    monkeypatch.setattr(state, "MONITORING_CONFIG", config)
    under = api.put("/api/admin/monitoring", json={**config, "min_interval_seconds": 120, "interval_seconds": 90})
    assert under.status_code == 400 and "below the minimum poll interval" in _detail(under)
    hard = api.put("/api/admin/monitoring", json={**config, "min_interval_seconds": 10})
    assert hard.status_code == 400 and "cannot be below 30" in _detail(hard)
    ok = api.put("/api/admin/monitoring", json={**config, "min_interval_seconds": 30, "interval_seconds": 45})
    assert ok.status_code == 200, ok.text
    assert (ok.json()["min_interval_seconds"], ok.json()["interval_seconds"]) == (30, 45)
    # The fan-out and one device's poll ceiling are settings too (MP-27).
    saved = api.put("/api/admin/monitoring", json={**config, "poll_concurrency": 48, "per_host_timeout_seconds": 120})
    assert saved.status_code == 200, saved.text
    assert (saved.json()["poll_concurrency"], saved.json()["per_host_timeout_seconds"]) == (48, 120)
    assert monitoring._poll_settings() == (48, 120.0)


# ── The poller keeps its interval (MP-27) ────────────────────────────────────


def test_concurrency_and_the_per_host_timeout_are_bounded_settings():
    sanitize = state._sanitize_monitoring_config
    assert (sanitize({})["poll_concurrency"], sanitize({})["per_host_timeout_seconds"]) == (16, 90)
    assert sanitize({"poll_concurrency": 0})["poll_concurrency"] == state.POLL_CONCURRENCY_MIN
    assert sanitize({"poll_concurrency": 10_000})["poll_concurrency"] == state.POLL_CONCURRENCY_MAX
    assert sanitize({"per_host_timeout_seconds": 1})["per_host_timeout_seconds"] == state.PER_HOST_TIMEOUT_MIN
    assert sanitize({"per_host_timeout_seconds": 10**6})["per_host_timeout_seconds"] == state.PER_HOST_TIMEOUT_MAX
    # The same bounds a remote poller applies to the settings it is sent.
    from netcontrol import remote_poller_protocol

    assert remote_poller_protocol._NUMBER_SETTINGS["poll_concurrency"] == (
        state.POLL_CONCURRENCY_MIN,
        state.POLL_CONCURRENCY_MAX,
    )
    assert remote_poller_protocol._NUMBER_SETTINGS["per_host_timeout_seconds"] == (
        state.PER_HOST_TIMEOUT_MIN,
        state.PER_HOST_TIMEOUT_MAX,
    )


async def test_the_next_sweep_is_timed_from_the_start_of_the_last(monkeypatch):
    async def overrides():
        return []

    monkeypatch.setattr(monitoring.db, "get_poll_interval_overrides", overrides)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 300)
    monkeypatch.setitem(state.MONITORING_CONFIG, "min_interval_seconds", 60)
    assert await monitoring._poll_sleep_seconds() == 300
    # A sweep that took 60 seconds leaves 240 to wait, not 300.
    assert await monitoring._poll_sleep_seconds(60.0) == 240
    # A sweep longer than the interval: the next one starts at once.
    assert await monitoring._poll_sleep_seconds(400.0) == 0


async def test_the_loop_passes_the_time_since_the_last_sweep_started(monkeypatch):
    import types

    import netcontrol.poller_health as poller_health

    asked: list[float] = []

    async def sleep_seconds(elapsed: float = 0.0) -> float:
        asked.append(elapsed)
        if len(asked) == 3:
            raise asyncio.CancelledError
        return 0.0

    async def timed_pass(_name, _run):
        await asyncio.sleep(0.3)  # the sweep itself

    monkeypatch.setattr(monitoring, "_poll_sleep_seconds", sleep_seconds)
    monkeypatch.setattr(monitoring, "random", types.SimpleNamespace(uniform=lambda _a, _b: 0.0))
    monkeypatch.setattr(poller_health, "timed_pass", timed_pass)
    with pytest.raises(asyncio.CancelledError):
        await monitoring._monitoring_poll_loop()
    assert asked[0] == 0.0
    # Measured from the start of the sweep, so the sweep's own time counts.
    assert asked[1] >= 0.29 and asked[2] >= 0.29


async def test_a_hosts_results_are_stored_in_poll_order():
    order = monitoring._HostStoreOrder()
    stored: list[str] = []
    first = order.ticket(7)
    second = order.ticket(7)
    other = order.ticket(8)

    async def store(name: str, ticket, host_id: int, delay: float) -> None:
        async with order.turn(host_id, ticket):
            await asyncio.sleep(delay)
            stored.append(name)

    # The second result of host 7 reaches its worker first, yet waits.
    await asyncio.gather(store("7b", second, 7, 0), store("8", other, 8, 0), store("7a", first, 7, 0.05))
    assert stored.index("7a") < stored.index("7b")
    assert stored[0] == "8"  # another host does not wait
    assert order._tail == {}
    # A ticket released without a store (a cancelled sweep) frees the next.
    dropped, after = order.ticket(9), order.ticket(9)
    order.release(9, dropped)
    async with order.turn(9, after):
        pass


def test_the_result_workers_follow_the_concurrency():
    assert monitoring._result_worker_count(1) == 1
    assert monitoring._result_worker_count(4) == 4
    assert monitoring._result_worker_count(256) == monitoring.RESULT_WORKERS_MAX


# 2,000 simulated hosts, each poll POLL_SECONDS of network wait and each
# store STORE_SECONDS of database wait, on a SCALE_INTERVAL interval.
FLEET_SIZE = 2000
POLL_SECONDS = 0.05
STORE_SECONDS = 0.01
SCALE_CONCURRENCY = 64
SCALE_INTERVAL = 10.0


async def test_a_2000_host_sweep_stays_inside_its_interval(sweep, monkeypatch):
    sweep.fleet.extend(
        {
            "id": host_id,
            "hostname": f"sim{host_id}",
            "ip_address": f"198.51.100.{host_id % 250}",
            "poll_interval_seconds": None,
            "group_interval": None,
        }
        for host_id in range(1, FLEET_SIZE + 1)
    )
    storing: set[int] = set()
    peak = {"stores": 0}
    stored: list[int] = []

    async def poll(h, cred, snmp_cfg):
        await asyncio.sleep(POLL_SECONDS)
        return {"poll_status": "ok"}

    async def store(h, res, rules, suppressions=None):
        host_id = int(h["id"])
        assert host_id not in storing  # one store of a host at a time
        storing.add(host_id)
        peak["stores"] = max(peak["stores"], len(storing))
        await asyncio.sleep(STORE_SECONDS)
        storing.discard(host_id)
        stored.append(host_id)
        return 0

    async def zero(*_args, **_kwargs):
        return 0

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", poll)
    monkeypatch.setattr(monitoring, "_process_poll_result", store)
    monkeypatch.setattr(monitoring, "_evaluate_not_polled", zero)
    monkeypatch.setitem(state.MONITORING_CONFIG, "poll_concurrency", SCALE_CONCURRENCY)

    started = time.monotonic()
    await sweep.run()
    took = time.monotonic() - started

    assert sweep.result["hosts_polled"] == FLEET_SIZE
    assert sorted(stored) == list(range(1, FLEET_SIZE + 1))
    assert peak["stores"] > 1  # stored by several workers
    serial_store = FLEET_SIZE * STORE_SECONDS
    print(
        f"\n2,000-host sweep: {took:.2f} s (interval {SCALE_INTERVAL:.0f} s, polls alone "
        f"{FLEET_SIZE * POLL_SECONDS / SCALE_CONCURRENCY:.2f} s, stores one at a time {serial_store:.0f} s, "
        f"{peak['stores']} stores at once)"
    )
    assert took < SCALE_INTERVAL
