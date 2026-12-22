"""IP SLA operation statistics and sensor readings as series
(netcontrol/measured_values.py): the reads, the series and rule metrics,
and the wiring into the poll, the samples and user alert rules.

Invented operations, sensors and addresses in the documentation ranges; no
device, SDK or network.
"""

from __future__ import annotations

import json

import pytest
import routes.database as db
from netcontrol import measured_values as mv, routing_health as rh, snmp_health as sh

from snmp_health_fakes import SYS_UPTIME, Agent, add_host, evaluate, open_alerts, poll, res


@pytest.fixture(autouse=True)
def _forget():
    mv.forget_all()
    yield
    mv.forget_all()


# ── IP SLA ───────────────────────────────────────────────────────────────────


def _jitter_op(index: int, *, received=98, rtt_sum=1960, lost=(1, 1, 0), mos=412, jitter=3, precision=1) -> dict:
    return {
        f"{rh.RTT_OPER_STATE}.{index}": 6,
        f"{rh.RTT_ADMIN_TAG}.{index}": "wan-voice",
        f"{mv.RTT_ADMIN_TYPE}.{index}": 9,
        f"{rh.RTT_ECHO_TARGET}.{index}": bytes([198, 51, 100, 10]),
        f"{mv.RTT_ECHO_PRECISION}.{index}": precision,
        f"{rh.RTT_LATEST_SENSE}.{index}": 1,
        f"{mv.RTT_LATEST_COMPLETION}.{index}": 21,
        f"{mv.JITTER_NUM_RTT}.{index}": received,
        f"{mv.JITTER_RTT_SUM}.{index}": rtt_sum,
        f"{mv.JITTER_LOSS_SD}.{index}": lost[0],
        f"{mv.JITTER_LOSS_DS}.{index}": lost[1],
        f"{mv.JITTER_MIA}.{index}": lost[2],
        f"{mv.JITTER_MOS}.{index}": mos,
        f"{mv.JITTER_AVG}.{index}": jitter,
    }


def _echo_op(index: int, sense: int, completion: int, state: int = 6) -> dict:
    return {
        f"{rh.RTT_OPER_STATE}.{index}": state,
        f"{rh.RTT_ADMIN_TAG}.{index}": "",
        f"{mv.RTT_ADMIN_TYPE}.{index}": 1,
        f"{rh.RTT_LATEST_SENSE}.{index}": sense,
        f"{mv.RTT_LATEST_COMPLETION}.{index}": completion,
    }


def _agent(values: dict) -> Agent:
    """Walked columns from the operation state and sensor type columns;
    every other value answered by GET."""
    walked = (rh.RTT_OPER_STATE, mv.CISCO_SENSORS.column(1), mv.ENTITY_SENSORS.column(1))
    rows = {k: v for k, v in values.items() if k.startswith(walked)}
    return Agent(rows, values)


async def test_a_jitter_operation_gives_rtt_jitter_loss_and_mos():
    agent = _agent(_jitter_op(10))
    read = await mv.read_ip_sla(1, agent.get, agent.walk_table)
    [item] = read["items"]
    assert item["name"] == "IP SLA 10 (wan-voice)"
    assert item["type"] == "UDP jitter" and item["target"] == "198.51.100.10"
    assert item["rtt_ms"] == 20.0
    assert item["jitter_ms"] == 3.0
    assert item["loss_pct"] == 2.0  # 2 lost of 100 sent
    assert item["mos"] == 4.12


def test_microsecond_precision_and_no_mos():
    values = {
        **{
            oid: _jitter_op(5, rtt_sum=4000, received=2, jitter=1500, precision=2, mos=0, lost=(0, 0, 0))[f"{oid}.5"]
            for oid in (*mv._OPERATION_COLUMNS, *mv._JITTER_COLUMNS)
        }
    }
    item = mv.operation_stats("5", values)
    assert item is not None
    assert item["rtt_ms"] == 2.0 and item["jitter_ms"] == 1.5
    assert item["loss_pct"] == 0.0 and item["mos"] is None


async def test_echo_operations_completed_timed_out_and_not_running():
    values = {
        **_echo_op(1, sense=1, completion=12),
        **_echo_op(2, sense=4, completion=0),  # timeout
        **_echo_op(3, sense=3, completion=900),  # over its threshold: completed
        **_echo_op(4, sense=0, completion=0),  # not yet run
        **_echo_op(5, sense=1, completion=7, state=2),  # stopped
    }
    agent = _agent(values)
    items = {i["index"]: i for i in (await mv.read_ip_sla(1, agent.get, agent.walk_table))["items"]}
    assert set(items) == {"1", "2", "3"}
    assert (items["1"]["rtt_ms"], items["1"]["loss_pct"]) == (12.0, 0.0)
    assert (items["2"]["rtt_ms"], items["2"]["loss_pct"]) == (None, 100.0)
    assert (items["3"]["rtt_ms"], items["3"]["loss_pct"]) == (900.0, 0.0)
    assert items["1"]["jitter_ms"] is None and items["1"]["mos"] is None


async def test_ip_sla_not_read_and_empty_table_skipped_for_an_hour():
    cut = Agent({}, cut={rh.RTT_OPER_STATE})
    assert await mv.read_ip_sla(1, cut.get, cut.walk_table) is None
    empty = Agent({})
    assert (await mv.read_ip_sla(2, empty.get, empty.walk_table))["items"] == []
    assert (await mv.read_ip_sla(2, empty.get, empty.walk_table))["items"] == []
    assert empty.walks == [rh.RTT_OPER_STATE]  # the second poll walked nothing
    silent = Agent({f"{rh.RTT_OPER_STATE}.1": 6}, silent_gets=True)
    assert await mv.read_ip_sla(3, silent.get, silent.walk_table) is None


def test_which_device_types_read_ip_sla():
    assert mv.reads_ip_sla("cisco_xe") and mv.reads_ip_sla("cisco_asa")
    assert not mv.reads_ip_sla("juniper_junos") and not mv.reads_ip_sla("apc_ups")


# ── Sensors ──────────────────────────────────────────────────────────────────


def _sensor(table: mv.SensorTable, index: int, kind: int, value: int, *, scale=9, precision=0, status=1, name=""):
    return {
        f"{table.column(1)}.{index}": kind,
        f"{table.column(2)}.{index}": scale,
        f"{table.column(3)}.{index}": precision,
        f"{table.column(4)}.{index}": value,
        f"{table.column(5)}.{index}": status,
        f"{sh.ENT_PHYSICAL_NAME}.{index}": name,
    }


def test_scaled_values():
    assert mv.scaled_value(42, 9, 0) == 42.0
    assert mv.scaled_value(12050, 8, 0) == 12.05  # millivolts
    assert mv.scaled_value(3315, 9, 3) == 3.315
    assert mv.scaled_value(5, 9, -1) == 50.0
    assert mv.scaled_value(None, 9, 0) is None


async def test_cisco_sensors_temperature_voltage_current():
    t = mv.CISCO_SENSORS
    values = {
        **_sensor(t, 1001, 8, 41, name="Inlet Temp"),
        **_sensor(t, 1002, 4, 12010, scale=8, name="PSU 1 12V"),
        **_sensor(t, 1003, 5, 2150, scale=8, name="PSU 1 Current"),
        **_sensor(t, 1004, 14, -312, precision=1, name="Te1/1 Rx Power"),  # optics: not a series here
        **_sensor(t, 1005, 8, 0, status=2, name="Broken Temp"),  # unavailable
        **_sensor(t, 1006, 8, 37),  # no name
    }
    agent = _agent(values)
    read = await mv.read_sensors(1, "cisco_xe", agent.get, agent.walk_table)
    assert read["source"] == "cisco_entity_sensor"
    items = {i["index"]: i for i in read["items"]}
    assert set(items) == {"1001", "1002", "1003", "1006"}
    assert items["1001"] == {"index": "1001", "name": "Inlet Temp", "kind": "temperature", "temperature_c": 41.0}
    assert items["1002"]["voltage_v"] == 12.01 and items["1003"]["current_a"] == 2.15
    assert items["1006"]["name"] == "sensor 1006"


async def test_cisco_falls_back_to_entity_sensor_mib_and_others_read_it():
    values = _sensor(mv.ENTITY_SENSORS, 7, 8, 55, name="CPU Temp")
    agent = _agent(values)
    read = await mv.read_sensors(1, "cisco_nxos", agent.get, agent.walk_table)
    assert read["source"] == "entity_sensor" and read["items"][0]["temperature_c"] == 55.0
    agent = _agent(values)
    assert (await mv.read_sensors(2, "arista_eos", agent.get, agent.walk_table))["items"][0]["name"] == "CPU Temp"
    assert mv.CISCO_SENSORS.column(1) not in agent.walks
    assert await mv.read_sensors(3, "apc_ups", agent.get, agent.walk_table) is None


async def test_sensors_not_read_when_a_walk_is_cut():
    agent = Agent({}, cut={mv.ENTITY_SENSORS.column(1)})
    assert await mv.read_sensors(1, "arista_eos", agent.get, agent.walk_table) is None


# ── Series and rule metrics ─────────────────────────────────────────────────


def _result(host_id: int = 1) -> dict:
    return {
        "host_id": host_id,
        "poll_status": "ok",
        mv.IP_SLA_KEY: {
            "items": [
                {"index": "1", "name": "IP SLA 1", "rtt_ms": 20.0, "jitter_ms": 3.0, "loss_pct": 0.0, "mos": 4.3},
                {"index": "2", "name": "IP SLA 2", "rtt_ms": 80.0, "jitter_ms": None, "loss_pct": 5.0, "mos": 3.6},
            ]
        },
        mv.SENSOR_KEY: {
            "items": [
                {"index": "10", "name": "Inlet", "kind": "temperature", "temperature_c": 31.0},
                {"index": "11", "name": "Outlet", "kind": "temperature", "temperature_c": 44.0},
                {"index": "12", "name": "12V", "kind": "voltage", "voltage_v": 11.8},
            ]
        },
    }


def test_host_metrics_highest_and_lowest():
    res = _result()
    assert mv.metric_value(res, "ip_sla_rtt_max_ms") == 80.0
    assert mv.metric_value(res, "ip_sla_jitter_max_ms") == 3.0
    assert mv.metric_value(res, "ip_sla_loss_max_pct") == 5.0
    assert mv.metric_value(res, "ip_sla_mos_min") == 3.6
    assert mv.metric_value(res, "sensor_temperature_max_c") == 44.0
    assert mv.metric_value(res, "sensor_voltage_min_v") == mv.metric_value(res, "sensor_voltage_max_v") == 11.8
    assert mv.metric_value(res, "sensor_current_max_a") is None  # no current sensor
    assert mv.metric_value({"host_id": 1}, "ip_sla_rtt_max_ms") is None  # not read


def test_sample_rows_per_item_and_host():
    rows = mv.metric_sample_rows(_result(5))
    per_item = [(m, json.loads(labels), v) for _h, m, labels, v in rows if labels != "{}"]
    assert ("ip_sla_rtt_ms", {"index": "2", "name": "IP SLA 2"}, 80.0) in per_item
    assert ("sensor_temperature_c", {"index": "11", "name": "Outlet"}, 44.0) in per_item
    assert not any(m == "ip_sla_jitter_ms" and lab["index"] == "2" for m, lab, _v in per_item)
    whole = {m: v for _h, m, labels, v in rows if labels == "{}"}
    assert whole["ip_sla_mos_min"] == 3.6 and "sensor_current_max_a" not in whole
    assert all(h == 5 for h, *_rest in rows)
    assert set(mv.SERIES_METRICS) >= {m for _h, m, _l, _v in rows}


def test_rule_metrics_and_remote_keys_are_known():
    from netcontrol import remote_poller_protocol
    from netcontrol.routes.metrics_engine import _DOWNSAMPLE_METRICS
    from netcontrol.routes.monitoring import _is_rule_metric, _metric_read_from_poll

    assert all(_is_rule_metric(m) for m in mv.METRICS)
    assert _metric_read_from_poll(_result(), "ip_sla_loss_max_pct") == 5.0
    assert _metric_read_from_poll({**_result(), "poll_status": "error"}, "ip_sla_loss_max_pct") is None
    assert set(mv.RESULT_KEYS) <= remote_poller_protocol.extra_result_keys()
    assert set(mv.SERIES_METRICS) <= set(_DOWNSAMPLE_METRICS)


# ── Wiring (test database) ──────────────────────────────────────────────────


async def test_samples_are_stored_with_labels():
    from netcontrol.routes.metrics_engine import emit_metric_samples_from_poll

    _group_id, host_id = await add_host("cisco_xe")
    await emit_metric_samples_from_poll(_result(host_id))
    samples = await db.query_metric_samples("ip_sla_rtt_ms", [host_id])
    assert sorted(s["value"] for s in samples) == [20.0, 80.0]
    assert {json.loads(s["labels_json"])["name"] for s in samples} == {"IP SLA 1", "IP SLA 2"}
    assert [s["value"] for s in await db.query_metric_samples("sensor_temperature_max_c", [host_id])] == [44.0]


async def test_a_user_rule_on_ip_sla_loss_raises_and_resolves():
    group_id, host_id = await add_host("cisco_xe")
    rule_id = await db.create_alert_rule("sla loss", "ip_sla_loss_max_pct", operator=">", value=1.0)
    rule = {"id": rule_id, "name": "sla loss", "metric": "ip_sla_loss_max_pct", "operator": ">", "value": 1.0}
    await evaluate(host_id, group_id, {**res(host_id), **_result(host_id)}, [rule])
    assert any(a["metric"] == "ip_sla_loss_max_pct" for a in (await open_alerts(host_id)).values())
    healed = _result(host_id)
    for item in healed[mv.IP_SLA_KEY]["items"]:
        item["loss_pct"] = 0.0
    await evaluate(host_id, group_id, {**res(host_id), **healed}, [rule])
    assert not any(a["metric"] == "ip_sla_loss_max_pct" for a in (await open_alerts(host_id)).values())


async def test_the_poll_reads_ip_sla_and_sensors(monkeypatch):
    _group_id, host_id = await add_host("cisco_xe")
    values = {
        f"{SYS_UPTIME}.0": 4200,
        **_jitter_op(10),
        **_sensor(mv.CISCO_SENSORS, 1001, 8, 39, name="Inlet Temp"),
    }
    agent = _agent(values)
    agent.rows[f"{SYS_UPTIME}.0"] = 4200
    host = {"id": host_id, "ip_address": "192.0.2.90", "hostname": "device-a", "device_type": "cisco_xe"}
    result = await poll(monkeypatch, host, agent)
    assert result[mv.IP_SLA_KEY]["items"][0]["mos"] == 4.12
    assert result[mv.SENSOR_KEY]["items"][0]["temperature_c"] == 39.0
