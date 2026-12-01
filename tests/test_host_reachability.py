"""Host down and unreachable hosts: the root cause classification
(``netcontrol.host_reachability``) and the alerts the poll sweep raises
from it (``netcontrol.routes.monitoring._evaluate_host_reachability``)."""

from __future__ import annotations

import netcontrol.routes.state as state
import pytest
import routes.database as db_module
from netcontrol import host_reachability as hr
from netcontrol.routes import monitoring
from netcontrol.routes.monitoring import _track_availability_from_poll

# ── Classification (pure) ────────────────────────────────────────────────────


def test_neighbor_map_is_both_ways_and_drops_self_links():
    assert hr.neighbor_map([(1, 2), (2, 3), (4, 4), (2, 1)]) == {1: {2}, 2: {1, 3}, 3: {2}}


def test_switch_down_is_the_root_cause_of_the_hosts_behind_it():
    # core(1) - dist(2) - access 3 and 4; dist and both access switches down.
    links = hr.neighbor_map([(1, 2), (2, 3), (2, 4)])
    result = hr.classify({2, 3, 4}, links)
    assert result[2] == hr.Reachability(2, True, unreachable=(3, 4))
    assert result[3] == hr.Reachability(3, False, behind=(2,))
    assert result[4] == hr.Reachability(4, False, behind=(2,))


def test_down_host_with_an_up_neighbor_is_a_root_cause_even_behind_another():
    # 3 is down behind 2 but also has an up neighbor 5 (a second path).
    links = hr.neighbor_map([(1, 2), (2, 3), (3, 5)])
    result = hr.classify({2, 3}, links)
    assert result[2].root_cause and result[3].root_cause
    assert result[2].unreachable == () and result[3].behind == ()


def test_several_root_causes_of_one_set_are_all_named():
    links = hr.neighbor_map([(1, 2), (1, 3), (2, 4), (3, 4)])
    result = hr.classify({2, 3, 4}, links)
    assert result[4] == hr.Reachability(4, False, behind=(2, 3))
    assert result[2].unreachable == (4,) and result[3].unreachable == (4,)


def test_isolated_set_gets_the_best_connected_host_as_its_root_cause():
    # A site whose every host is down: 11 has the most links.
    links = hr.neighbor_map([(10, 11), (11, 12), (11, 13)])
    result = hr.classify({10, 11, 12, 13}, links)
    assert result[11] == hr.Reachability(11, True, unreachable=(10, 12, 13))
    assert all(result[h].behind == (11,) for h in (10, 12, 13))


def test_isolated_set_tie_goes_to_the_lowest_id():
    links = hr.neighbor_map([(21, 22)])
    result = hr.classify({21, 22}, links)
    assert result[21].root_cause and result[22].behind == (21,)


def test_host_with_no_links_is_its_own_root_cause():
    result = hr.classify({7, 8}, {})
    assert result == {7: hr.Reachability(7, True), 8: hr.Reachability(8, True)}


def test_separate_down_sets_are_classified_apart():
    links = hr.neighbor_map([(1, 2), (2, 3), (4, 5)])
    result = hr.classify({2, 3, 5}, links)
    assert result[2].unreachable == (3,)
    assert result[5] == hr.Reachability(5, True)


# ── Sweep alerts (database) ──────────────────────────────────────────────────


async def _host(group_id: int, name: str, last_octet: int, *, confirmed: bool = True) -> int:
    return await db_module.add_host(group_id, name, f"192.0.2.{last_octet}", address_confirmed=confirmed)


async def _poll(host_id: int, status: str) -> None:
    """Store a poll and its availability transition, as the sweep does."""
    poll_id = await db_module.create_monitoring_poll(host_id, poll_status=status)
    await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)


async def _link(source: int, target: int, protocol: str = "cdp") -> None:
    await db_module.upsert_topology_link(
        source, "192.0.2.250", f"Gi0/{target}", target, "", f"peer-{target}", "Gi0/1", protocol
    )


async def _open_alerts() -> dict[int, dict]:
    rows = await db_module.get_monitoring_alerts(acknowledged=False)
    found: dict[int, dict] = {}
    for row in rows:
        if row["metric"] in hr.METRICS:
            assert row["host_id"] not in found, "one open host alert per host"
            found[row["host_id"]] = row
    return found


@pytest.fixture
def spy_alerts(monkeypatch):
    """Every create_monitoring_alert call the evaluation makes (still made)."""
    calls: list[dict] = []
    real = db_module.create_monitoring_alert

    async def spy(**kwargs):
        calls.append(kwargs)
        return await real(**kwargs)

    monkeypatch.setattr(db_module, "create_monitoring_alert", spy)
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 15)
    return calls


async def _site() -> dict[str, int]:
    """core - dist - acc-01 / acc-02, a BGP session core - acc-01 (not a
    layer 2 link), and a lone host with no links. Every host polled up."""
    await db_module.init_db()
    group_id = await db_module.create_group("reachability-test")
    ids = {
        "core": await _host(group_id, "core-01", 1),
        "dist": await _host(group_id, "dist-01", 2),
        "acc1": await _host(group_id, "acc-01", 3),
        "acc2": await _host(group_id, "acc-02", 4),
        "lone": await _host(group_id, "lone-01", 5),
    }
    await _link(ids["core"], ids["dist"])
    await _link(ids["acc1"], ids["dist"], "lldp")
    await _link(ids["dist"], ids["acc2"])
    await _link(ids["core"], ids["acc1"], "bgp")
    for host_id in ids.values():
        await _poll(host_id, "ok")
    ids["group"] = group_id
    return ids


async def _fail(*host_ids: int, times: int = 2) -> None:
    for _ in range(times):
        for host_id in host_ids:
            await _poll(host_id, "error")


async def test_switch_down_raises_one_page_and_info_for_the_hosts_behind(spy_alerts):
    ids = await _site()
    await _fail(ids["dist"], ids["acc1"], ids["acc2"], ids["lone"])

    assert await monitoring._evaluate_host_reachability([]) == 4
    alerts = await _open_alerts()
    root = alerts[ids["dist"]]
    assert (root["metric"], root["severity"], root["alert_type"]) == ("host_down", "critical", "status")
    assert root["dedup_key"] == f"{ids['dist']}:host_down:status"
    assert root["message"].startswith("Host is down since ")
    assert root["message"].endswith(" UTC; 2 hosts behind it are unreachable: acc-01, acc-02")
    for name in ("acc1", "acc2"):
        behind = alerts[ids[name]]
        assert (behind["metric"], behind["severity"]) == ("host_unreachable", "info")
        assert behind["message"] == "Unreachable behind dist-01 (down)"
    assert alerts[ids["lone"]]["metric"] == "host_down"
    assert ids["core"] not in alerts

    by_host = {c["host_id"]: c for c in spy_alerts}
    assert by_host[ids["dist"]]["notify"] is True
    assert by_host[ids["acc1"]]["notify"] is False and by_host[ids["acc2"]]["notify"] is False
    assert all(c["hold_acknowledged"] is True and c["cooldown_minutes"] == 15 for c in spy_alerts)

    # Nothing changed: nothing is written again.
    spy_alerts.clear()
    assert await monitoring._evaluate_host_reachability([]) == 0
    assert spy_alerts == []


async def test_message_names_only_the_hosts_of_the_alerts_own_group(spy_alerts):
    """Alerts are read by group: a host of another group is counted, not named."""
    ids = await _site()
    far = await _host(await db_module.create_group("reachability-other"), "far-01", 6)
    await _link(ids["dist"], far)
    await _poll(far, "ok")
    await _fail(ids["dist"], ids["acc1"], far)

    await monitoring._evaluate_host_reachability([])
    alerts = await _open_alerts()
    assert alerts[ids["dist"]]["message"].endswith(
        " UTC; 2 hosts behind it are unreachable: acc-01, 1 host in another group"
    )
    assert alerts[ids["acc1"]]["message"] == "Unreachable behind dist-01 (down)"
    assert alerts[far]["message"] == "Unreachable behind 1 host in another group (down)"


async def test_acknowledged_alert_is_held_then_cleared_so_the_next_outage_alerts(spy_alerts):
    ids = await _site()
    await _fail(ids["lone"])
    await monitoring._evaluate_host_reachability([])
    first = (await _open_alerts())[ids["lone"]]
    await db_module.acknowledge_monitoring_alert(first["id"], "operator")

    # Still down: the acknowledgement holds, no new alert and nothing written.
    await _poll(ids["lone"], "error")
    spy_alerts.clear()
    await monitoring._evaluate_host_reachability([])
    assert ids["lone"] not in await _open_alerts()
    assert spy_alerts == []

    # It answers: the held alert is cleared.
    await _poll(ids["lone"], "ok")
    await monitoring._evaluate_host_reachability([])
    assert (await db_module.get_monitoring_alert(first["id"]))["cleared_at"]

    # Down again: a new alert, not a count on the acknowledged one.
    await _fail(ids["lone"])
    await monitoring._evaluate_host_reachability([])
    assert (await _open_alerts())[ids["lone"]]["id"] != first["id"]


async def test_host_is_reported_only_after_n_failed_polls(spy_alerts, monkeypatch):
    ids = await _site()
    await _fail(ids["lone"], times=1)
    assert await monitoring._evaluate_host_reachability([]) == 0
    assert await _open_alerts() == {}

    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 1)
    assert await monitoring._evaluate_host_reachability([]) == 1
    assert (await _open_alerts())[ids["lone"]]["metric"] == "host_down"


async def test_host_awaiting_confirmation_is_never_reported_down(spy_alerts):
    await db_module.init_db()
    group_id = await db_module.create_group("reachability-awaiting")
    host_id = await _host(group_id, "new-01", 9, confirmed=False)
    await _fail(host_id)
    assert await monitoring._evaluate_host_reachability([]) == 0
    assert await _open_alerts() == {}


async def test_suppressed_root_raises_nothing_and_still_hides_the_hosts_behind(spy_alerts):
    ids = await _site()
    await _fail(ids["dist"], ids["acc1"], ids["acc2"])
    suppressions = [{"host_id": ids["dist"], "group_id": None, "metric": ""}]
    await monitoring._evaluate_host_reachability(suppressions)
    alerts = await _open_alerts()
    assert ids["dist"] not in alerts
    assert alerts[ids["acc1"]]["metric"] == "host_unreachable"
    assert alerts[ids["acc1"]]["message"] == "Unreachable behind dist-01 (down)"


async def test_root_cause_back_promotes_the_hosts_behind_then_all_resolve(spy_alerts):
    ids = await _site()
    await _fail(ids["dist"], ids["acc1"], ids["acc2"])
    await monitoring._evaluate_host_reachability([])

    await _poll(ids["dist"], "ok")
    spy_alerts.clear()
    assert await monitoring._evaluate_host_reachability([]) == 2
    alerts = await _open_alerts()
    assert ids["dist"] not in alerts
    for name in ("acc1", "acc2"):
        assert alerts[ids[name]]["metric"] == "host_down"
        assert alerts[ids[name]]["message"].endswith(" UTC")
    assert {c["host_id"] for c in spy_alerts if c["notify"]} == {ids["acc1"], ids["acc2"]}
    resolved = await db_module.get_monitoring_alerts(acknowledged=True)
    by_metric = {(r["host_id"], r["metric"]): r["acknowledged_by"] for r in resolved}
    assert by_metric[(ids["dist"], "host_down")] == "auto-resolved (host answers again)"
    assert by_metric[(ids["acc1"], "host_unreachable")] == "auto-resolved (root cause changed)"

    await _poll(ids["acc1"], "ok")
    await _poll(ids["acc2"], "ok")
    assert await monitoring._evaluate_host_reachability([]) == 0
    assert await _open_alerts() == {}


async def test_polls_rows_say_down_or_unreachable_behind(spy_alerts):
    ids = await _site()
    other_group = await db_module.create_group("reachability-other")
    await _fail(ids["dist"], ids["acc1"])
    rows = [{"host_id": ids[name]} for name in ("core", "dist", "acc1")] + [{"host_id": None}]

    await monitoring.annotate_host_reachability(rows, {})
    core, dist, acc1, unpolled = rows
    assert (core["reachability"], core["unreachable_behind"], core["down_since"]) == ("", [], None)
    assert dist["reachability"] == "down" and dist["down_since"]
    assert (acc1["reachability"], acc1["unreachable_behind"]) == ("unreachable", ["dist-01"])
    assert unpolled["reachability"] == ""

    # A caller limited to another group is not told the root cause's name.
    await monitoring.annotate_host_reachability(rows, {"group_ids": frozenset({other_group})})
    assert (rows[2]["reachability"], rows[2]["unreachable_behind"]) == ("unreachable", [])
    await monitoring.annotate_host_reachability(rows, {"group_ids": frozenset({ids["group"]})})
    assert rows[2]["unreachable_behind"] == ["dist-01"]


async def test_dashboard_device_rows_say_down_since_and_behind(spy_alerts):
    import netcontrol.app as app_module

    ids = await _site()
    await _fail(ids["dist"], ids["acc1"])

    payload = await app_module._build_dashboard()
    rows = {row["host_id"]: row for row in payload.value["device_health"]}
    assert rows[ids["dist"]]["reachability"] == "down" and rows[ids["dist"]]["down_since"]
    assert (rows[ids["acc1"]]["reachability"], rows[ids["acc1"]]["unreachable_behind"]) == (
        "unreachable",
        ["dist-01"],
    )
    assert (rows[ids["core"]]["reachability"], rows[ids["core"]]["down_since"]) == ("", None)


async def test_sweep_runs_the_evaluation_with_its_suppressions(monkeypatch):
    await db_module.init_db()
    seen: list[list[dict]] = []

    async def fake_evaluate(suppressions=None):
        seen.append(suppressions)
        return 3

    monkeypatch.setattr(monitoring, "_evaluate_host_reachability", fake_evaluate)
    result = await monitoring._run_monitoring_poll_once(force=True, host_ids=frozenset())
    assert result["alerts_created"] == 3
    assert seen == [[]]


def test_host_down_after_polls_setting_is_kept_between_1_and_10():
    sanitize = state._sanitize_monitoring_config
    assert sanitize({})["host_down_after_polls"] == 2
    assert sanitize({"host_down_after_polls": 0})["host_down_after_polls"] == 1
    assert sanitize({"host_down_after_polls": 99})["host_down_after_polls"] == 10
    assert sanitize({"host_down_after_polls": 4})["host_down_after_polls"] == 4
