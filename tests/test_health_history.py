"""Host health over time (``netcontrol.health_history``): the state changes
the poll sweep stores in ``host_health_transitions``, with their top reason.

The sweeps here are the app's own (``_run_monitoring_poll_once``); only the
read of the device is a stand-in. Covers, with invented data: one row per
change over repeated polls, down and back, a restart with and without a
change, a lost race between two sweeps, which hosts are recorded, what the
stored reason may name, and retention,
and the line a window of it draws (``health_history.history``).
"""

from __future__ import annotations

import importlib
import json

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import health_history, host_health, poll_schedule, poll_staleness

import pg_raw


def _forget(monkeypatch) -> None:
    """The process memory of the poller, as a new process has it."""
    monkeypatch.setattr(poll_schedule, "SCHEDULE", poll_schedule.PollSchedule())
    monkeypatch.setattr(monitoring, "_POLL_BACKOFF", {})
    monkeypatch.setattr(monitoring, "_HOST_POLLS_RUNNING", {})
    monkeypatch.setattr(monitoring, "_HOST_REACHABILITY_LAST", [0.0])
    monkeypatch.setattr(poll_staleness, "_FIRST_SEEN", {})
    monitoring.clear_critical_interface_cache()


@pytest.fixture
def readings(monkeypatch):
    """What each device answers the next poll with, by host id: fields of the
    poll result, or None when it does not answer."""
    for key, value in {
        "enabled": True,
        "host_down_after_polls": 2,
        "cpu_threshold": 90,
        "icmp_enabled": False,
        "critical_links_auto": False,
    }.items():
        monkeypatch.setitem(state.MONITORING_CONFIG, key, value)
    _forget(monkeypatch)
    answers: dict[int, dict | None] = {}

    async def poll(host, cred, snmp_cfg):
        answer = answers.get(int(host["id"]), {})
        if answer is None:
            raise TimeoutError("no answer")
        return {**monitoring._blank_poll_result(int(host["id"])), **answer}

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", poll)
    yield answers
    monitoring.clear_critical_interface_cache()


async def _host(group_id: int, name: str, last_octet: int) -> int:
    return await db.add_host(group_id, name, f"192.0.2.{last_octet}", address_confirmed=True)


async def _sweep(times: int = 1, **kwargs) -> None:
    for _ in range(times):
        await monitoring._run_monitoring_poll_once(force=True, **kwargs)


async def _history(host_id: int) -> list[tuple[str, str, str | None]]:
    """``(old state, new state, kind of the top reason)`` per stored change."""
    rows = await pg_raw.fetch("SELECT * FROM host_health_transitions WHERE host_id = $1 ORDER BY id", host_id)
    return [(r["old_state"], r["new_state"], (json.loads(r["top_reason"] or "{}")).get("kind")) for r in rows]


async def _last_reason(host_id: int) -> dict:
    return json.loads(
        await pg_raw.fetchval(
            "SELECT top_reason FROM host_health_transitions WHERE host_id = $1 ORDER BY id DESC LIMIT 1", host_id
        )
    )


async def test_repeated_polls_store_one_row_per_change_with_its_top_reason(readings):
    host = await _host(await db.create_group("history-a"), "core-01", 11)
    await _sweep(3)
    assert await _history(host) == [("unknown", "ok", None)]

    readings[host] = {"cpu_percent": 95.0}
    await _sweep(3)
    (_first, (old, new, kind)) = await _history(host)
    assert (old, kind) == ("ok", "alert") and new in ("warning", "critical")
    reason = await _last_reason(host)
    assert set(reason) == set(host_health.reason_fields())
    assert (reason["metric"], reason["value"], reason["threshold"]) == ("cpu", 95.0, 90.0)
    assert reason["alert_id"] and reason["message"] and reason["severity"] == new

    readings[host] = {"cpu_percent": 10.0}
    await _sweep(2)
    assert (await _history(host))[2:] == [(new, "ok", None)]


async def test_a_host_down_and_back_is_two_changes(readings):
    host = await _host(await db.create_group("history-b"), "edge-01", 12)
    await _sweep()
    readings[host] = None
    await _sweep()
    # One failed poll does not report a host down yet.
    assert await _history(host) == [("unknown", "ok", None)]
    await _sweep(3)
    assert (await _history(host))[1:] == [("ok", "down", "host_down")]
    readings[host] = {}
    await _sweep(2)
    assert (await _history(host))[2:] == [("down", "ok", None)]


async def _restart(monkeypatch) -> None:
    """Start again on the same database: new connections, the start-up
    schema and migration pass, empty process memory."""
    await db.close_db_pool()
    await db.init_db()
    importlib.reload(health_history)
    _forget(monkeypatch)


async def test_a_restart_adds_no_row_and_the_next_change_follows_the_stored_state(readings, monkeypatch):
    group = await db.create_group("history-c")
    steady, changing = await _host(group, "steady-01", 13), await _host(group, "changing-01", 14)
    readings.update({steady: {"cpu_percent": 95.0}, changing: {"cpu_percent": 95.0}})
    await _sweep(2)
    before = {h: await _history(h) for h in (steady, changing)}
    assert [len(rows) for rows in before.values()] == [1, 1]
    bad = before[changing][0][1]
    assert bad != "ok"

    await _restart(monkeypatch)
    await _sweep(2)
    assert {h: await _history(h) for h in (steady, changing)} == before

    # Recovered while Plexus was stopped: one change, from the stored state.
    await _restart(monkeypatch)
    readings[changing] = {"cpu_percent": 10.0}
    await _sweep(2)
    assert await _history(changing) == [*before[changing], (bad, "ok", None)]
    assert await _history(steady) == before[steady]


async def test_a_sweep_that_lost_the_race_adds_nothing(readings):
    host = await _host(await db.create_group("history-d"), "core-02", 15)
    await _sweep()
    (row,) = await db.list_host_health_states([host])
    change = (host, row["last_id"], "ok", "critical", None)
    await db.record_host_health_transitions([change])
    await db.record_host_health_transitions([change])
    assert await _history(host) == [("unknown", "ok", None), ("ok", "critical", None)]


async def test_only_polled_hosts_are_recorded_and_a_partial_sweep_records_its_own(readings):
    group = await db.create_group("history-e")
    polled, other = await _host(group, "polled-01", 16), await _host(group, "other-01", 17)
    off = await _host(group, "off-01", 18)
    for host in (polled, other, off):
        await db.create_monitoring_poll(host, poll_status="ok")
    await pg_raw.execute("UPDATE hosts SET monitoring_mode = 'off' WHERE id = $1", off)
    waiting = await db.add_host(group, "waiting-01", "192.0.2.19", address_confirmed=False)
    await db.create_monitoring_poll(waiting, poll_status="ok")
    never = await _host(group, "never-01", 20)

    await _sweep(host_ids=frozenset({polled}))
    assert await _history(polled) == [("unknown", "ok", None)]
    assert await _history(other) == []
    assert await health_history.record() == 1
    assert await _history(other) == [("unknown", "ok", None)]
    for host in (off, waiting, never):
        assert await _history(host) == []


async def test_an_unreachable_reason_names_only_hosts_of_the_hosts_own_group(readings):
    group_a, group_b = await db.create_group("history-f"), await db.create_group("history-g")
    dist = await _host(group_a, "dist-01", 21)
    same, elsewhere = await _host(group_a, "acc-01", 22), await _host(group_b, "acc-02", 23)
    core = await _host(group_a, "core-03", 24)
    for local, remote, octet, name in (
        (core, dist, 21, "dist-01"),
        (dist, same, 22, "acc-01"),
        (dist, elsewhere, 23, "acc-02"),
    ):
        await db.upsert_topology_link(
            local,
            "192.0.2.24" if local == core else "192.0.2.21",
            f"Gi0/{octet}",
            remote,
            f"192.0.2.{octet}",
            name,
            "Gi0/1",
        )
    await _sweep()
    readings.update({dist: None, same: None, elsewhere: None})
    await _sweep(2)
    for host in (same, elsewhere):
        assert (await _history(host))[-1] == ("ok", "unreachable", "host_unreachable")
    assert (await _last_reason(same))["message"] == "Unreachable behind dist-01"
    assert (await _last_reason(elsewhere))["message"] == "Unreachable behind a down host"


async def test_retention_keeps_the_newest_old_change_of_each_host(readings, monkeypatch):
    group = await db.create_group("history-h")
    changed, steady = await _host(group, "old-01", 25), await _host(group, "old-02", 26)
    for host, new_state, days in (
        (changed, "ok", 900),
        (changed, "critical", 800),
        (changed, "warning", 10),
        (steady, "ok", 900),
    ):
        await pg_raw.execute(
            "INSERT INTO host_health_transitions (host_id, new_state, transition_at)"
            " VALUES ($1, $2, now() - make_interval(days => $3))",
            host,
            new_state,
            days,
        )
    monkeypatch.setitem(state.MONITORING_CONFIG, "sla_retention_days", 400)
    assert "host_health_transitions" not in await monitoring.run_retention_cleanup()
    assert [new for _old, new, _kind in await _history(changed)] == ["critical", "warning"]
    assert [new for _old, new, _kind in await _history(steady)] == ["ok"]


# ── the line over a window ───────────────────────────────────────────────────


async def _store(host: int, new_state: str, hours_ago: float, reason: dict | None = None, old: str = "unknown") -> None:
    await pg_raw.execute(
        "INSERT INTO host_health_transitions (host_id, old_state, new_state, top_reason, transition_at)"
        " VALUES ($1, $2, $3, $4, now() - make_interval(secs => $5))",
        host,
        old,
        new_state,
        json.dumps(reason) if reason else None,
        hours_ago * 3600.0,
    )


async def test_a_day_window_opens_with_the_state_carried_in_and_lists_only_its_own_changes(readings):
    host = await _host(await db.create_group("history-line-a"), "line-01", 31)
    await _store(host, "ok", 100)  # long before the day
    await _store(host, "critical", 30, {"kind": "alert", "message": "CPU high"}, old="ok")  # before the day
    await _store(host, "ok", 5, old="critical")
    await _store(host, "down", 2, {"kind": "host_down", "message": "No answer"}, old="ok")

    day = await health_history.history(host, 24, None)
    assert day["state_at_start"] == "critical"
    assert day["reason_at_start"]["message"] == "CPU high"
    assert [(c["old_state"], c["new_state"]) for c in day["changes"]] == [("critical", "ok"), ("ok", "down")]
    assert day["changes"][1]["reason"]["message"] == "No answer"
    assert day["changes"][0]["reason"] is None
    assert day["end"] > day["start"] and day["tracked_until"] == day["end"]


async def test_a_week_window_reaches_the_changes_a_day_leaves_before_its_start(readings):
    host = await _host(await db.create_group("history-line-b"), "line-02", 32)
    await _store(host, "ok", 100)
    await _store(host, "critical", 30, old="ok")
    await _store(host, "ok", 5, old="critical")

    week = await health_history.history(host, 168, None)
    assert week["state_at_start"] is None  # the week opens before the first stored change
    assert [c["new_state"] for c in week["changes"]] == ["ok", "critical", "ok"]
    assert (await health_history.history(host, 24, None))["state_at_start"] == "critical"


async def test_a_host_with_no_stored_change_has_an_empty_line(readings):
    host = await _host(await db.create_group("history-line-c"), "line-03", 33)
    line = await health_history.history(host, 24, None)
    assert line["state_at_start"] is None and line["reason_at_start"] is None and line["changes"] == []
    assert line["polled"] is True  # polled by default; it has just no poll yet


async def test_a_host_still_polled_is_tracked_to_the_window_end_and_one_left_out_only_to_its_last_poll(readings):
    host = await _host(await db.create_group("history-line-d"), "line-04", 34)
    await _sweep(2)
    polled = await health_history.history(host, 24, None)
    assert polled["polled"] is True and polled["tracked_until"] == polled["end"]
    assert [c["new_state"] for c in polled["changes"]] == ["ok"]

    await pg_raw.execute("UPDATE hosts SET monitoring_mode = 'off' WHERE id = $1", host)
    await pg_raw.execute("UPDATE monitoring_polls SET polled_at = now() - interval '2 hours' WHERE host_id = $1", host)
    off = await health_history.history(host, 24, None)
    assert off["polled"] is False and off["tracked_until"] is not None and off["tracked_until"] < off["end"]
    assert off["changes"] == polled["changes"]


async def test_a_service_reason_the_caller_may_not_read_is_blanked(readings, monkeypatch):
    host = await _host(await db.create_group("history-line-e"), "line-05", 35)
    reason = {
        "kind": "service",
        "severity": "critical",
        "message": "Service payroll is down",
        "subject": {"type": "service", "id": 7, "name": "payroll"},
    }
    await _store(host, "critical", 3, reason, old="ok")

    async def get_service(service_id):
        return {"id": service_id}

    monkeypatch.setattr(db, "get_service", get_service)
    monkeypatch.setattr(health_history, "service_readable", lambda service, readable: readable is None)
    allowed = (await health_history.history(host, 24, None))["changes"][0]["reason"]
    assert allowed["subject"]["name"] == "payroll"
    hidden = (await health_history.history(host, 24, frozenset({host})))["changes"][0]["reason"]
    assert hidden["message"] == health_history.HIDDEN_SERVICE_MESSAGE and hidden["subject"] is None
    assert (hidden["kind"], hidden["severity"]) == ("service", "critical")
    assert "payroll" not in json.dumps(hidden)


async def test_a_host_is_not_tracked_to_now_while_polling_is_off_or_its_address_is_unconfirmed(readings, monkeypatch):
    host = await _host(await db.create_group("history-line-f"), "line-06", 36)
    await _sweep(2)
    await pg_raw.execute("UPDATE monitoring_polls SET polled_at = now() - interval '10 hours' WHERE host_id = $1", host)
    on = await health_history.history(host, 24, None)
    assert on["polled"] is True and on["tracked_until"] == on["end"]

    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    off = await health_history.history(host, 24, None)
    assert off["polled"] is False and off["tracked_until"] < off["end"]
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)

    await pg_raw.execute("UPDATE hosts SET address_confirmed = 0 WHERE id = $1", host)
    unconfirmed = await health_history.history(host, 24, None)
    assert unconfirmed["polled"] is False and unconfirmed["tracked_until"] < unconfirmed["end"]


# ── the roll-up by group and site ────────────────────────────────────────────


async def _site_host(group_id: int, name: str, last_octet: int, site_id: int | None) -> int:
    host = await _host(group_id, name, last_octet)
    await db.create_monitoring_poll(host, poll_status="ok")
    if site_id is not None:
        await pg_raw.execute("UPDATE hosts SET site_id = $1 WHERE id = $2", site_id, host)
    return host


async def _rollup_world() -> dict[str, int]:
    """Groups A and B, sites North and South. a1 (A, North) is ok a day and
    down for the last 6 hours, a2 (A, South) is ok, b1 (B, South) is warning,
    b2 (B, no site) has no change stored."""
    group_a, group_b = await db.create_group("rollup-a"), await db.create_group("rollup-b")
    north = (await db.create_geo_site(name="Rollup North"))["id"]
    south = (await db.create_geo_site(name="Rollup South"))["id"]
    ids = {
        "group_a": group_a,
        "group_b": group_b,
        "north": north,
        "south": south,
        "a1": await _site_host(group_a, "roll-a1", 41, north),
        "a2": await _site_host(group_a, "roll-a2", 42, south),
        "b1": await _site_host(group_b, "roll-b1", 43, south),
        "b2": await _site_host(group_b, "roll-b2", 44, None),
    }
    await _store(ids["a1"], "ok", 48)
    await _store(ids["a1"], "down", 6, old="ok")
    await _store(ids["a2"], "ok", 48)
    await _store(ids["b1"], "warning", 12, old="ok")
    return ids


def _by_name(result: dict) -> dict[str, dict]:
    return {b["name"]: b for b in result["buckets"]}


async def test_rollup_by_group_counts_hosts_now_and_the_share_of_time_per_state(readings):
    ids = await _rollup_world()
    result = await health_history.rollup("group", 24, None)
    groups = _by_name(result)
    assert [b["name"] for b in result["buckets"]] == ["rollup-a", "rollup-b"]  # worst (down) first
    a, b = groups["rollup-a"], groups["rollup-b"]
    assert (a["id"], a["hosts"], a["worst"]) == (ids["group_a"], 2, "down")
    assert (a["current"]["down"], a["current"]["ok"]) == (1, 1)
    # a1: 18 h ok then 6 h down, a2: 24 h ok.
    assert a["share"]["down"] == pytest.approx(12.5, abs=0.1) and a["share"]["ok"] == pytest.approx(87.5, abs=0.1)
    assert (b["hosts"], b["worst"], b["current"]["unknown"], b["current"]["warning"]) == (2, "warning", 1, 1)
    assert b["share"]["warning"] == 100.0  # b2 has no known state: no time counted


async def test_rollup_by_site_has_a_bucket_for_hosts_with_no_site(readings):
    ids = await _rollup_world()
    sites = _by_name(await health_history.rollup("site", 24, None))
    assert set(sites) == {"Rollup North", "Rollup South", "No site"}
    assert (sites["Rollup North"]["id"], sites["Rollup North"]["worst"]) == (ids["north"], "down")
    assert sites["Rollup South"]["hosts"] == 2 and sites["Rollup South"]["worst"] == "warning"
    assert sites["No site"]["id"] is None and sites["No site"]["share"] is None


async def test_rollup_by_device_type_mixes_groups_and_sites_and_lists_nothing_for_a_healthy_type(readings):
    ids = await _rollup_world()
    for name, device_type in (("a2", "apc_ups"), ("b2", "apc_ups"), ("b1", "cisco_ios")):
        await pg_raw.execute("UPDATE hosts SET device_type = $1 WHERE id = $2", device_type, ids[name])
    types = _by_name(await health_history.rollup("device_type", 24, None))
    assert set(types) == {"cisco_ios", "apc_ups"}
    ios, ups = types["cisco_ios"], types["apc_ups"]
    assert (ios["id"], ios["hosts"], ios["worst"]) == ("cisco_ios", 2, "down")
    assert [h["host_id"] for h in ios["flagged"]] == [ids["a1"], ids["b1"]]
    assert (ups["hosts"], ups["worst"], ups["flagged"]) == (2, "ok", [])
    assert ups["current"]["unknown"] == 1 and ups["share"]["ok"] == 100.0
    assert len(ups["points"]) == health_history.TREND_POINTS
    mine = _by_name(await health_history.rollup("device_type", 24, frozenset({ids["a2"]})))
    assert {n: b["hosts"] for n, b in mine.items()} == {"apc_ups": 1}


async def test_rollup_counts_only_the_hosts_the_caller_reads(readings):
    ids = await _rollup_world()
    readable = frozenset({ids["a2"], ids["b1"]})  # one host of each group, both in South
    groups = _by_name(await health_history.rollup("group", 24, readable))
    assert {n: b["hosts"] for n, b in groups.items()} == {"rollup-a": 1, "rollup-b": 1}
    assert groups["rollup-a"]["worst"] == "ok"  # a1's down state is not theirs
    sites = _by_name(await health_history.rollup("site", 24, readable))
    assert set(sites) == {"Rollup South"} and sites["Rollup South"]["hosts"] == 2
    assert (await health_history.rollup("site", 24, frozenset()))["buckets"] == []


async def test_rollup_flags_the_hosts_its_counts_name_and_draws_each_trend(readings):
    ids = await _rollup_world()
    for readable in (None, frozenset({ids["a2"], ids["b1"], ids["b2"]})):
        for by in ("group", "site"):
            for bucket in (await health_history.rollup(by, 24, readable))["buckets"]:
                states = [h["state"] for h in bucket["flagged"]]
                assert {s: states.count(s) for s in set(states)} == {
                    s: n for s, n in bucket["current"].items() if n and s not in ("ok", "unknown")
                }
                assert readable is None or {h["host_id"] for h in bucket["flagged"]} <= readable
                assert len(bucket["points"]) == health_history.TREND_POINTS
    everyone = (await health_history.rollup("site", 24, None))["buckets"]
    flagged = {h["host_id"]: h for b in everyone for h in b["flagged"]}
    assert flagged and all(h["since"] and h["hostname"] and h["ip_address"] for h in flagged.values())
    assert ids["a1"] in flagged
    mine = (await health_history.rollup("site", 24, frozenset({ids["a2"]})))["buckets"]
    assert [b["flagged"] for b in mine] == [[]]
    assert {p["score"] for p in mine[0]["points"]} <= {None, 100.0}


async def test_rollup_counts_an_unreachable_host_in_its_state_time_and_worst_state(readings):
    group = await db.create_group("rollup-unreachable")
    gone = await _site_host(group, "roll-u1", 51, None)
    fine = await _site_host(group, "roll-u2", 52, None)
    await _store(gone, "ok", 48)
    await _store(gone, "unreachable", 12, old="ok")
    await _store(fine, "ok", 48)
    bucket = _by_name(await health_history.rollup("group", 24, None))["rollup-unreachable"]
    assert bucket["current"]["unreachable"] == 1 and bucket["current"]["ok"] == 1
    assert bucket["current"]["unknown"] == 0 and bucket["worst"] == "unreachable"
    # u1: 12 h ok then 12 h unreachable; u2: 24 h ok.
    assert bucket["seconds"]["unreachable"] == pytest.approx(12 * 3600, abs=60)
    assert bucket["share"]["unreachable"] == pytest.approx(25.0, abs=0.1)
    assert bucket["share"]["ok"] == pytest.approx(75.0, abs=0.1)
    # Unreachable ranks between critical and down.
    await _store(fine, "critical", 1, old="ok")
    assert _by_name(await health_history.rollup("group", 24, None))["rollup-unreachable"]["worst"] == "unreachable"
    await _store(fine, "down", 0.5, old="critical")
    assert _by_name(await health_history.rollup("group", 24, None))["rollup-unreachable"]["worst"] == "down"


async def test_rollup_leaves_out_a_host_that_is_not_polled(readings):
    ids = await _rollup_world()
    await pg_raw.execute("UPDATE hosts SET monitoring_mode = 'off' WHERE id = $1", ids["a1"])
    a = _by_name(await health_history.rollup("group", 24, None))["rollup-a"]
    assert a["hosts"] == 1 and a["worst"] == "ok"


# ── the network health figure and trend ──────────────────────────────────────


async def test_trend_follows_changing_health_and_counts_missing_history_apart(readings):
    ids = await _rollup_world()
    result = await health_history.trend(24, None)
    # Now: a2 ok, a1 down, b1 warning; b2 has no stored state.
    assert (result["hosts"], result["known"], result["healthy"], result["score"]) == (4, 3, 1, 33.3)
    assert result["current"]["unknown"] == 1
    points = result["points"]
    assert len(points) == health_history.TREND_POINTS and points[-1]["at"] == result["end"]
    # 18+ h ago: a1 and a2 ok, b1 not yet known.
    assert (points[0]["score"], points[0]["hosts"]) == (100.0, 2)
    assert (points[-1]["score"], points[-1]["hosts"]) == (33.3, 3)
    await _store(ids["a1"], "ok", 0.01, old="down")
    assert (await health_history.trend(24, None))["score"] == 66.7


async def test_trend_counts_only_the_hosts_the_caller_reads(readings):
    ids = await _rollup_world()
    mine = await health_history.trend(24, frozenset({ids["a2"], ids["b2"]}))
    assert (mine["hosts"], mine["known"], mine["score"]) == (2, 1, 100.0)
    assert {p["score"] for p in mine["points"]} == {100.0}
    nothing = await health_history.trend(24, frozenset())
    assert (nothing["hosts"], nothing["score"]) == (0, None)


async def test_trend_has_no_score_where_nothing_is_stored(readings, monkeypatch):
    group = await db.create_group("trend-new")
    host = await _site_host(group, "trend-n1", 61, None)
    empty = await health_history.trend(24, None)
    assert (empty["hosts"], empty["known"], empty["score"]) == (1, 0, None)
    assert {p["score"] for p in empty["points"]} == {None}
    # A first change half way through: the stretches before it stay unknown.
    await _store(host, "critical", 12, old="unknown")
    line = [p["score"] for p in (await health_history.trend(24, None))["points"]]
    assert line[:14] == [None] * 14 and line[15:] == [0.0] * 15
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    assert (await health_history.trend(24, None))["hosts"] == 0
