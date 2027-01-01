"""CATO-SOCKET-MIB 20261116 objects with invented values, no live Socket."""

import json
import time

import pytest
import routes.database as db
from netcontrol import flapping, host_health, interface_choices
from netcontrol.integrations.cato import snmp as cato
from netcontrol.integrations.cato.sample import build_sample_raw
from netcontrol.integrations.software.versions import classify_host
from netcontrol.remote_poller_protocol import InvalidResult, clean_result
from netcontrol.routes import monitoring, remote_pollers, state
from routes.db import monitoring as db_monitoring

import pg_raw
from snmp_health_fakes import SYS_UPTIME, Agent, add_host, open_alerts, poll

BASE = "1.3.6.1.4.1.64366.1"
WAN = f"{BASE}.2.1.1"
TUNNEL = f"{BASE}.3.1.1"
SCALARS = {
    f"{BASE}.1.3.0": build_sample_raw()["sites"][0]["devices"][0]["identifier"],
    f"{BASE}.1.4.0": "v28.0.25303",
    f"{BASE}.1.6.0": 3,
    f"{BASE}.1.9.0": 1,
}
ROWS = {
    f"{WAN}.2.10": "WAN",
    f"{WAN}.2.2": "INTERFACE_WAN",
    f"{WAN}.2.3": "LAN",
    f"{WAN}.3.2": "outlet-a",
    f"{WAN}.3.3": "",
    f"{WAN}.4.2": "Cable disconnected",
    f"{WAN}.4.3": "down",
    f"{TUNNEL}.2.88": 2,
    f"{TUNNEL}.3.88": 7,
    f"{TUNNEL}.2.71": 2,
    f"{TUNNEL}.3.71": 0,
}


async def test_socket_objects_and_independent_tunnel_indexes():
    agent = Agent(ROWS, SCALARS)
    status = await cato.read_socket_status(agent.get, agent.walk_table)
    assert agent.asked() == set(SCALARS)
    assert set(agent.walks) == {WAN, TUNNEL}
    assert cato.host_identity(status) == ("", "v28.0.25303", SCALARS[f"{BASE}.1.3.0"])
    assert (status["ha_role"], status["ha_state"]) == (3, 1)
    assert [link["index"] for link in status["wan_links"]] == ["2", "10"]
    assert status["wan_links"][0]["outlet_id"] == "outlet-a"
    assert status["wan_links"][0]["state"] == "Cable disconnected"
    assert status["cloud_tunnels"] == [
        {"index": "71", "if_index": "2", "status_code": 0},
        {"index": "88", "if_index": "2", "status_code": 7},
    ]
    # No guessing from role, health, tunnel codes, or a port description.
    assert cato.alert_checks(status) == []
    assert cato.cleared_alerts(status, []) == []
    assert cato.socket_metric_samples(7, status) == []


async def test_no_answer_skips_walks_and_missing_values_are_not_zero():
    agent = Agent(ROWS, silent_gets=True)
    assert await cato.read_socket_status(agent.get, agent.walk_table) == {}
    assert agent.walks == []
    older = Agent({}, {f"{BASE}.1.3.0": "N/A", f"{BASE}.1.4.0": "v28"})
    assert await cato.read_socket_status(older.get, older.walk_table) == {"version": "v28"}


async def test_cut_walk_does_not_clear_or_hide_the_other_table():
    agent = Agent(ROWS, SCALARS, cut={WAN})
    status = await cato.read_socket_status(agent.get, agent.walk_table)
    assert "wan_links" not in status and len(status["cloud_tunnels"]) == 2
    assert cato.cleared_alerts(status, []) == []
    assert cato.metric_value(status, cato.WAN_DOWN) is None
    agent.cut = {TUNNEL}
    status = await cato.read_socket_status(agent.get, agent.walk_table)
    assert "cloud_tunnels" not in status and len(status["wan_links"]) == 2


async def test_wan_metric_and_alert_keys_are_per_host_and_port():
    agent = Agent(ROWS, SCALARS)
    interfaces = {"2": cato.interface_reading(1, 2, 0, None), "10": cato.interface_reading(1, 1, 42, 99)}
    status = await cato.read_socket_status(agent.get, agent.walk_table, interfaces=interfaces)
    assert status["wan_links"][0]["in_octets"] == "0"
    assert "out_octets" not in status["wan_links"][0]
    assert cato.socket_metric_samples(7, status) == [
        (7, "cato_wan_links_down", "{}", 1.0),
        (7, "cato_wan_up", '{"if_index": "2"}', 0.0),
        (7, "cato_wan_up", '{"if_index": "10"}', 1.0),
    ]
    assert monitoring._is_rule_metric(cato.WAN_DOWN)
    assert monitoring._metric_read_from_poll({"poll_status": "ok", "cato_socket": status}, cato.WAN_DOWN) == 1
    assert monitoring._metric_read_from_poll({"poll_status": "error", "cato_socket": status}, cato.WAN_DOWN) is None
    checks = cato.alert_checks(status)
    assert [(c["metric"], c["instance"]) for c in checks] == [("cato_wan_down", "2")]
    assert cato.cleared_alerts(status, checks) == ["10"]
    assert len({cato.alert_dedup_key(h, i) for h in (7, 8) for i in ("2", "10")}) == 4

    for admin, oper in ((1, 4), (2, 2), (0, 2)):
        interfaces["2"] = cato.interface_reading(admin, oper, None, None)
        partial = await cato.read_socket_status(agent.get, agent.walk_table, interfaces=interfaces)
        assert cato.metric_value(partial, cato.WAN_DOWN) is None
        assert cato.alert_checks(partial) == []
        assert cato.cleared_alerts(partial, []) == ["10"]


async def _socket_poll(monkeypatch, host, *, port_two="down", cut=None):
    oper = "1.3.6.1.2.1.2.2.1.8"
    admin = "1.3.6.1.2.1.2.2.1.7"
    rows = {
        **ROWS,
        f"{SYS_UPTIME}.0": 4200,
        f"{oper}.10": 1,
        f"{admin}.2": 1,
        f"{admin}.10": 1,
        "1.3.6.1.2.1.2.2.1.3.2": 6,
        "1.3.6.1.2.1.31.1.1.1.1.2": "uplink-a",
        "1.3.6.1.2.1.31.1.1.1.1.10": "uplink-b",
        "1.3.6.1.2.1.31.1.1.1.6.2": 2**54 + 1,
        "1.3.6.1.2.1.31.1.1.1.10.2": 123,
    }
    if port_two is not None:
        rows[f"{oper}.2"] = 1 if port_two == "up" else 2
    return await poll(monkeypatch, host, Agent(rows, SCALARS, cut=cut))


async def test_poll_stores_socket_identity_counters_and_holds_alert_until_recovery(monkeypatch):
    group_id, host_id = await add_host("cato_socket")
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    result = await _socket_poll(monkeypatch, host)
    status = result["cato_socket"]
    assert clean_result(host_id, result)[0]["cato_socket"] == status
    await monitoring._process_poll_result(host, result, [])
    stored = await db.get_host_vendor_status(host_id)
    assert stored["kind"] == "cato_socket" and stored["status"] == status
    assert status["wan_links"][0]["in_octets"] == str(2**54 + 1)
    assert status["wan_links"][0]["out_octets"] == "123"
    updated = await db.get_host(host_id)
    assert updated["serial_number"] == SCALARS[f"{BASE}.1.3.0"]
    assert classify_host(updated["device_type"], updated["model"], updated["software_version"])[0] == "cato-socket"
    assert updated["software_version"] == "v28.0.25303"
    assert [s["value"] for s in await db.query_metric_samples(cato.WAN_DOWN, [host_id])] == [1.0]
    key = cato.alert_dedup_key(host_id, "2")
    assert key in await open_alerts(host_id)

    partial = await _socket_poll(monkeypatch, host, port_two="up", cut={WAN})
    await monitoring._process_poll_result(host, partial, [])
    assert key in await open_alerts(host_id)
    missing = await _socket_poll(monkeypatch, host, port_two=None)
    await monitoring._process_poll_result(host, missing, [])
    assert key in await open_alerts(host_id)
    recovered = await _socket_poll(monkeypatch, host, port_two="up")
    await monitoring._process_poll_result(host, recovered, [])
    assert cato.metric_value(recovered["cato_socket"], cato.WAN_DOWN) == 0
    assert key not in await open_alerts(host_id)


@pytest.mark.parametrize("remote,by_type", [(False, False), (True, False), (True, True)])
async def test_excluded_wan_is_absent_from_status_metrics_and_alerts(monkeypatch, remote, by_type):
    _, host_id = await add_host("cato_socket")
    host = await db.get_host(host_id)
    key = cato.alert_dedup_key(host_id, "2")
    # Changing a choice while a warning is open retires it, without
    # reporting that the still-down port recovered.
    await db.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="status",
        metric=cato.ALERT_WAN_DOWN,
        message="WAN interface 2 is down",
        dedup_key=key,
        hold_acknowledged=True,
    )
    resolved = []

    async def on_resolve(event):
        resolved.append(event["metric"])

    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", on_resolve)
    if by_type:
        monkeypatch.setitem(state.MONITORING_CONFIG, "interface_skip_types", [6])
    else:
        await db.set_interface_setting(
            host_id, "uplink-a", monitored=False, in_bandwidth_mbps=None, out_bandwidth_mbps=None
        )
    interface_choices.clear_settings_cache()
    try:
        result = await _socket_poll(monkeypatch, host)
        if remote:
            result, _ = clean_result(host_id, result)
        await monitoring._process_poll_result(host, result, [])
        saved = (await db.get_host_vendor_status(host_id))["status"]
        assert [link["index"] for link in saved["wan_links"]] == ["10"]
        assert not saved["cloud_tunnels"]
        assert [row["value"] for row in await db.query_metric_samples(cato.WAN_DOWN, [host_id])] == [0]
        samples = await db.query_metric_samples("cato_wan_up", [host_id])
        assert [json.loads(row["labels_json"]) for row in samples] == [{"if_index": "10"}]
        assert key not in await open_alerts(host_id)
        assert cato.ALERT_WAN_DOWN not in resolved
    finally:
        interface_choices.clear_settings_cache()


@pytest.mark.parametrize("last", ["up", "down"])
async def test_flapping_replaces_wan_warning_until_settled(monkeypatch, last):
    _, host_id = await add_host("cato_socket")
    host = await db.get_host(host_id)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "critical")
    monkeypatch.setitem(state.MONITORING_CONFIG, "flap_change_count", 2)
    monkeypatch.setitem(state.MONITORING_CONFIG, "flap_window_minutes", 30)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 60)
    notices = []

    async def raised(event):
        notices.append(("raised", event["metric"]))

    async def resolved(event):
        notices.append(("resolved", event["metric"]))

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", raised)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", resolved)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)

    async def read_port(status, *, cut=None):
        result = await _socket_poll(monkeypatch, host, port_two=status, cut=cut)
        await monitoring._process_poll_result(host, result, [], suppressions=[])

    await read_port("up")
    await read_port("down")
    assert ("raised", cato.ALERT_WAN_DOWN) in notices
    notices.clear()
    await read_port("up")
    assert notices == [("raised", flapping.INTERFACE_METRIC)]
    (flap,) = (await open_alerts(host_id)).values()
    assert flap["metric"] == flapping.INTERFACE_METRIC
    notices.clear()

    # IF-MIB sees the change even when the Socket WAN walk is cut short.
    for reading, cut in (("down", {WAN}), ("down", None), ("up", None), (last, None)):
        await read_port(reading, cut=cut)
        assert [a["id"] for a in (await open_alerts(host_id)).values()] == [flap["id"]]
        assert not notices

    await pg_raw.execute(
        "UPDATE availability_transitions SET transition_at = '2020-01-01 00:00:00' WHERE host_id = $1", host_id
    )
    await read_port(last)
    if last == "down":
        assert notices == [("raised", cato.ALERT_WAN_DOWN)]
        assert set(await open_alerts(host_id)) == {cato.alert_dedup_key(host_id, "2")}
    else:
        assert notices == [("resolved", flapping.INTERFACE_METRIC)]
        assert not await open_alerts(host_id)


async def test_invalid_remote_socket_rows_cannot_replace_status_or_break_health(monkeypatch):
    _, host_id = await add_host("cato_socket")
    host = await db.get_host(host_id)
    await monitoring._process_poll_result(host, await _socket_poll(monkeypatch, host), [])
    saved = await db.get_host_vendor_status(host_id)
    link = saved["status"]["wan_links"][0]
    tunnel = saved["status"]["cloud_tunnels"][0]
    malformed = [
        {"version": []},
        {"ha_role": True},
        {"wan_links": [None]},
        {"wan_links": [link, link]},
        {"wan_links": [{**link, "index": "2:3"}]},
        {"wan_links": [{**link, "state": 1}]},
        {"wan_links": [{**link, "in_octets": str(2**64)}]},
        {"wan_links": [{**link, "oper_state": "maybe"}]},
        {"cloud_tunnels": [None]},
        {"cloud_tunnels": [{**tunnel, "index": []}]},
        {"cloud_tunnels": [{**tunnel, "if_index": "-1"}]},
        {"cloud_tunnels": [{**tunnel, "status_code": "up"}]},
    ]
    for status in malformed:
        with pytest.raises(InvalidResult):
            clean_result(host_id, {"cato_socket": status})
        assert host_health._vendor_reasons({**saved, "status": status}) == []

    async def targets(_poller_id, *, own_failed_over):
        return [(host, None, {})]

    monkeypatch.setattr(remote_pollers, "_poller_targets", targets)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    entry = {"host_id": host_id, "polled_at": time.time(), "result": {"cato_socket": {"wan_links": [None]}}}
    counts = await remote_pollers._store_results({"id": 1, "name": "branch"}, [entry])
    assert counts["invalid"] == 1 and counts["accepted"] == 0
    assert await db.get_host_vendor_status(host_id) == saved
