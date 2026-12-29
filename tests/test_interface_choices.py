"""Interface polling choices and the added interface reads
(netcontrol/interface_choices.py, the poll's interface walks and rates).

- the skip rules (type, name or alias pattern) and an interface's own
  monitored choice decide which rows of a poll are kept; the rows left out
  are stored per host and listed by the API;
- a bandwidth in and out replaces the speed for utilization;
- the poll reads the alias, type, CRC errors and broadcast / multicast
  packets, which are stored and charted as rates;
- a device without the 64-bit octet counters still gets rates from the
  32-bit ones, wrap-aware.

Invented hosts and addresses only."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import routes.database as db
from netcontrol import interface_choices
from netcontrol.routes import metrics_engine, monitoring
from netcontrol.routes.metrics_engine import (
    POLL_32_COUNTER_SOURCE,
    POLL_COUNTER_SOURCE,
    _traffic_rates,
    db_time_text,
)

import pg_raw
from mcp_helpers import admin_client
from snmp_health_fakes import SYS_UPTIME, Agent, add_host, poll

IF_OPER = "1.3.6.1.2.1.2.2.1.8"
IF_ADMIN = "1.3.6.1.2.1.2.2.1.7"
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
IF_HIGH_SPEED = "1.3.6.1.2.1.31.1.1.1.15"
IF_HC_IN = "1.3.6.1.2.1.31.1.1.1.6"
IF_HC_OUT = "1.3.6.1.2.1.31.1.1.1.10"
IF_IN_ERRORS = "1.3.6.1.2.1.2.2.1.14"
IF_OUT_ERRORS = "1.3.6.1.2.1.2.2.1.20"
IF_IN_DISCARDS = "1.3.6.1.2.1.2.2.1.13"
IF_OUT_DISCARDS = "1.3.6.1.2.1.2.2.1.19"
IF_IN_OCTETS = "1.3.6.1.2.1.2.2.1.10"
IF_OUT_OCTETS = "1.3.6.1.2.1.2.2.1.16"
IF_SPEED = "1.3.6.1.2.1.2.2.1.5"
EXTRA = interface_choices.EXTRA_COLUMNS


def _iface(idx: int, name: str, **extra) -> dict:
    row = {
        "if_index": idx,
        "name": name,
        "status": "up",
        "speed_mbps": 1000,
        "in_octets": 0,
        "out_octets": 0,
        "in_errors": 0,
        "out_errors": 0,
        "in_discards": 0,
        "out_discards": 0,
        "alias": "",
        "if_type": 6,
    }
    row.update(extra)
    return row


def _result(host_id: int, details: list[dict]) -> dict:
    res = monitoring._blank_poll_result(host_id)
    res["if_details"] = details
    res["if_up_count"] = sum(1 for d in details if d["status"] == "up")
    res["if_down_count"] = sum(1 for d in details if d["status"] == "down")
    return res


# ── Which rows are kept ──────────────────────────────────────────────────────


def test_rules_by_type_and_name_and_the_own_choice_overrides_them():
    config = {"interface_skip_types": [24], "interface_skip_name_pattern": "^Vlan|unused"}
    res = _result(
        1,
        [
            _iface(1, "Gi1/0/1"),
            _iface(2, "Loopback0", if_type=24),
            _iface(3, "Vlan10", if_type=136, status="down"),
            _iface(4, "Gi1/0/4", alias="unused port", status="down"),
            _iface(5, "Gi1/0/5"),
            _iface(6, "Loopback1", if_type=24),
        ],
    )
    settings = {
        "Gi1/0/5": {"monitored": 0},
        "Loopback1": {"monitored": 1, "in_bandwidth_mbps": 50.0, "out_bandwidth_mbps": None},
        "Gi1/0/1": {"monitored": None, "in_bandwidth_mbps": 100.0, "out_bandwidth_mbps": 20.0},
    }
    skipped = interface_choices.apply(res, settings, config)
    assert [i["name"] for i in res["if_details"]] == ["Gi1/0/1", "Loopback1"]
    assert {s["name"]: s["reason"] for s in skipped} == {
        "Loopback0": "type",
        "Vlan10": "name",
        "Gi1/0/4": "name",
        "Gi1/0/5": "setting",
    }
    # The counts are those of the rows kept.
    assert (res["if_up_count"], res["if_down_count"], res["if_admin_down"]) == (2, 0, 0)
    gi1 = res["if_details"][0]
    assert (gi1["in_bandwidth_mbps"], gi1["out_bandwidth_mbps"]) == (100.0, 20.0)
    assert res["if_details"][1]["in_bandwidth_mbps"] == 50.0
    assert "out_bandwidth_mbps" not in res["if_details"][1]


def test_no_rules_keep_every_row_untouched():
    res = _result(1, [_iface(1, "Gi1/0/1"), _iface(2, "Loopback0", if_type=24)])
    before = json.dumps(res, sort_keys=True)
    assert interface_choices.apply(res, {}, {"interface_skip_types": [], "interface_skip_name_pattern": ""}) == []
    assert json.dumps(res, sort_keys=True) == before


def test_setting_validation():
    assert interface_choices.validate_skip_types(["24", 135, 24]) == [24, 135]
    for bad in ("24", [0], [1001], [True], ["x"]):
        try:
            interface_choices.validate_skip_types(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    assert interface_choices.validate_skip_pattern("  ^Vlan ") == "^Vlan"
    for bad in ("(", "x" * 300):
        try:
            interface_choices.validate_skip_pattern(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    assert interface_choices.validate_bandwidth("", "in") is None
    assert interface_choices.validate_bandwidth(2.5, "in") == 2.5
    for bad in (0, -1, "x", 1e9):
        try:
            interface_choices.validate_bandwidth(bad, "in")
        except ValueError:
            continue
        raise AssertionError(bad)
    # The stored config drops what the API refuses.
    cfg = state._sanitize_monitoring_config(
        {"interface_skip_types": [24, "x", 2000], "interface_skip_name_pattern": "(", "status_poll_interval_seconds": 3}
    )
    assert cfg["interface_skip_types"] == [24]
    assert cfg["interface_skip_name_pattern"] == ""
    assert cfg["status_poll_interval_seconds"] == 10
    assert state._sanitize_monitoring_config({"status_poll_interval_seconds": 0})["status_poll_interval_seconds"] == 0


# ── Rates: bandwidth override and the 32-bit counters ────────────────────────

T0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


def _prev(in_octets: int, out_octets: int, source: str = POLL_COUNTER_SOURCE) -> dict:
    return {"in_octets": in_octets, "out_octets": out_octets, "polled_at": db_time_text(T0), "counter_source": source}


def test_bandwidth_override_sets_utilization_per_direction():
    now = T0 + timedelta(seconds=100)
    # 10 Mbit/s in, 5 Mbit/s out over 100 s.
    iface = _iface(1, "Gi1/0/1", in_octets=125_000_000, out_octets=62_500_000)
    plain = _traffic_rates(iface, _prev(0, 0), now)
    assert round(plain["if_utilization_pct"], 3) == 1.0  # 10 of 1000 Mbit/s
    iface.update(in_bandwidth_mbps=100.0, out_bandwidth_mbps=5.0)
    over = _traffic_rates(iface, _prev(0, 0), now)
    # Out: 5 of 5 Mbit/s is the higher of 10 % in and 100 % out.
    assert round(over["if_utilization_pct"], 3) == 100.0
    assert over["if_in_rate_bps"] == plain["if_in_rate_bps"] == 10_000_000


def test_32_bit_counters_give_rates_and_wrap():
    now = T0 + timedelta(seconds=100)
    iface = _iface(1, "Fa0/1", in_octets=1_000, out_octets=2_000, counter_bits=32)
    # The counter wrapped past 2**32 since the last read.
    rates = _traffic_rates(iface, _prev(2**32 - 249_000, 0, POLL_32_COUNTER_SOURCE), now)
    assert rates["if_in_rate_bps"] == (250_000 * 8) / 100
    # A stored 64-bit baseline is never mixed with 32-bit counters.
    assert _traffic_rates(iface, _prev(0, 0), now)["if_in_rate_bps"] is None
    assert metrics_engine.poll_counter_source(iface) == POLL_32_COUNTER_SOURCE
    assert metrics_engine.is_poll_counter_source(POLL_32_COUNTER_SOURCE)


def test_32_bit_counter_drop_after_a_restart_is_a_reset_not_a_wrap():
    now = T0 + timedelta(seconds=100)
    iface = _iface(1, "Fa0/1", in_octets=1_000, out_octets=2_000, counter_bits=32)
    prev = _prev(2**32 - 249_000, 0, POLL_32_COUNTER_SOURCE)
    # Same drop, but the uptime showed a restart: no rate, no fabricated spike.
    rates = _traffic_rates(iface, prev, now, restarted=True)
    assert rates["if_in_rate_bps"] is None and rates["if_out_rate_bps"] is None
    assert metrics_engine._counter_delta(2**32 - 10, 5, bits=32, restarted=True) is None
    assert metrics_engine._counter_delta(100, 500, bits=32, restarted=True) == 400


# ── The poll's walks ─────────────────────────────────────────────────────────


def _rows(idx: int, **columns) -> dict:
    return {f"{oid}.{idx}": value for oid, value in columns.items()}


async def test_the_poll_reads_alias_type_and_the_added_counters(monkeypatch):
    _group, host_id = await add_host("cisco_ios")
    rows = {
        f"{SYS_UPTIME}.0": 1000,
        **_rows(1, **{IF_OPER: 1, IF_ADMIN: 1, IF_NAME: "Gi1/0/1", IF_HIGH_SPEED: 1000, IF_HC_IN: 500, IF_HC_OUT: 600}),
        **_rows(1, **{IF_IN_ERRORS: 1, IF_OUT_ERRORS: 2, IF_IN_DISCARDS: 3, IF_OUT_DISCARDS: 4}),
        **_rows(
            1,
            **{
                EXTRA["ifAlias"]: "uplink to core",
                EXTRA["ifType"]: 6,
                EXTRA["dot3StatsFCSErrors"]: 7,
                EXTRA["ifHCInBroadcastPkts"]: 8,
                EXTRA["ifHCOutBroadcastPkts"]: 9,
                EXTRA["ifHCInMulticastPkts"]: 10,
                EXTRA["ifHCOutMulticastPkts"]: 11,
            },
        ),
    }
    agent = Agent(rows)
    result = await poll(monkeypatch, {"id": host_id, "ip_address": "192.0.2.90", "device_type": "cisco_ios"}, agent)
    (iface,) = result["if_details"]
    assert iface["alias"] == "uplink to core" and iface["if_type"] == 6
    assert (iface["in_crc_errors"], iface["in_broadcast_pkts"], iface["out_broadcast_pkts"]) == (7, 8, 9)
    assert (iface["in_multicast_pkts"], iface["out_multicast_pkts"]) == (10, 11)
    assert (iface["in_octets"], iface["out_octets"]) == (500, 600)
    assert "counter_bits" not in iface
    # Every interface had its 64-bit counters: the 32-bit ones were not walked.
    assert IF_IN_OCTETS not in agent.walks


async def test_a_device_without_64_bit_counters_falls_back_to_32_bit(monkeypatch):
    _group, host_id = await add_host("cisco_ios")
    rows = {
        f"{SYS_UPTIME}.0": 1000,
        **_rows(2, **{IF_OPER: 1, IF_ADMIN: 1, IF_IN_OCTETS: 1234, IF_OUT_OCTETS: 5678, IF_SPEED: 100_000_000}),
        **_rows(2, **{IF_IN_ERRORS: 0, IF_OUT_ERRORS: 0, IF_IN_DISCARDS: 0, IF_OUT_DISCARDS: 0}),
        "1.3.6.1.2.1.2.2.1.2.2": "FastEthernet0/2",
    }
    result = await poll(
        monkeypatch, {"id": host_id, "ip_address": "192.0.2.90", "device_type": "cisco_ios"}, Agent(rows)
    )
    (iface,) = result["if_details"]
    assert (iface["in_octets"], iface["out_octets"], iface["counter_bits"]) == (1234, 5678, 32)
    assert iface["speed_mbps"] == 100
    assert iface["in_crc_errors"] is None and iface["alias"] == ""


async def test_the_poll_tells_an_empty_description_from_one_not_returned(monkeypatch):
    _group, host_id = await add_host("cisco_ios")
    rows = {f"{SYS_UPTIME}.0": 1000}
    for idx in (1, 2, 3):
        rows.update(_rows(idx, **{IF_OPER: 1, IF_ADMIN: 1, IF_NAME: f"Gi1/0/{idx}"}))
    rows[f"{EXTRA['ifAlias']}.1"] = "uplink to core"
    rows[f"{EXTRA['ifAlias']}.2"] = ""
    result = await poll(
        monkeypatch, {"id": host_id, "ip_address": "192.0.2.90", "device_type": "cisco_ios"}, Agent(rows)
    )
    expected = [("uplink to core", True), ("", True), ("", False)]
    assert [(i["alias"], i["alias_read"]) for i in result["if_details"]] == expected


# ── Stored: rows left out, the counters' rates, the API ──────────────────────


async def test_rows_left_out_are_not_stored_and_are_listed(monkeypatch):
    interface_choices.clear_settings_cache()
    interface_choices.forget_skipped()
    _group, host_id = await add_host("cisco_ios")
    host = await db.get_host(host_id)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_skip_types", [24])
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_skip_name_pattern", "")
    details = [_iface(1, "Gi1/0/1", in_octets=10, out_octets=10), _iface(2, "Loopback0", if_type=24)]
    await monitoring._process_poll_result(host, _result(host_id, details), [])
    stored = await pg_raw.fetch("SELECT DISTINCT if_name FROM interface_ts WHERE host_id = $1", host_id)
    assert [r["if_name"] for r in stored] == ["Gi1/0/1"]
    skipped = await db.get_host_skipped_interfaces(host_id)
    assert [(s["name"], s["reason"]) for s in skipped] == [("Loopback0", "type")]

    # Kept by its own choice from the next poll.
    await db.set_interface_setting(
        host_id, "Loopback0", monitored=True, in_bandwidth_mbps=10.0, out_bandwidth_mbps=None
    )
    interface_choices.clear_settings_cache()
    await monitoring._process_poll_result(host, _result(host_id, details), [])
    stored = await pg_raw.fetch("SELECT DISTINCT if_name FROM interface_ts WHERE host_id = $1", host_id)
    assert sorted(r["if_name"] for r in stored) == ["Gi1/0/1", "Loopback0"]
    assert await db.get_host_skipped_interfaces(host_id) == []
    # Nothing set any more: the row goes.
    await db.set_interface_setting(
        host_id, "Loopback0", monitored=None, in_bandwidth_mbps=None, out_bandwidth_mbps=None
    )
    assert await db.get_interface_settings(host_id) == {}


async def test_added_counters_are_stored_as_rates(monkeypatch):
    _group, host_id = await add_host("cisco_ios")
    t = [T0 + timedelta(seconds=60 * k) for k in range(3)]

    def _details(k: int, *, crc: bool = True) -> list[dict]:
        extra = {"in_broadcast_pkts": 1000 * k, "out_broadcast_pkts": 0, "in_multicast_pkts": 60 * k}
        extra["out_multicast_pkts"] = 0
        extra["in_crc_errors"] = 6 * k if crc else None
        return [_iface(1, "Gi1/0/1", in_errors=60 * k, **extra)]

    for k in range(3):
        rates = await metrics_engine.compute_interface_rates(host_id, _details(k), read_at=t[k])
        await metrics_engine.store_interface_error_metrics_from_poll(host_id, _details(k), rates)
    samples = await pg_raw.fetch(
        "SELECT metric_name, value FROM metric_samples WHERE host_id = $1 ORDER BY metric_name", host_id
    )
    values = {r["metric_name"]: r["value"] for r in samples}
    assert values["if_in_errors_rate"] == 1.0
    assert values["if_in_crc_errors_rate"] == 0.1
    assert round(values["if_in_broadcast_pkts_rate"], 3) == round(1000 / 60, 3)
    assert values["if_in_multicast_pkts_rate"] == 1.0
    # A device without the CRC counter: the errors still get their rate.
    other = await db.add_host(_group, "device-b", "192.0.2.91", "cisco_ios")
    for k in range(3):
        rates = await metrics_engine.compute_interface_rates(other, _details(k, crc=False), read_at=t[k])
        await metrics_engine.store_interface_error_metrics_from_poll(other, _details(k, crc=False), rates)
    names = {
        r["metric_name"]
        for r in await pg_raw.fetch("SELECT DISTINCT metric_name FROM metric_samples WHERE host_id = $1", other)
    }
    assert "if_in_errors_rate" in names and "if_in_crc_errors_rate" not in names
    detail = await db.get_interface_error_trending(host_id, if_index=1)
    assert {s["metric_name"] for s in detail} >= {"if_in_crc_errors_rate", "if_in_broadcast_pkts_rate"}


def test_the_interface_choices_api(monkeypatch, request):
    interface_choices.clear_settings_cache()
    interface_choices.forget_skipped()
    client = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_skip_types", [24])
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_skip_name_pattern", "")

    async def _setup() -> int:
        group_id = await db.create_group("choices-api")
        host_id = await db.add_host(group_id, "device-c", "192.0.2.92", "cisco_ios")
        host = await db.get_host(host_id)
        details = [_iface(1, "Gi1/0/1", in_octets=10, out_octets=10), _iface(2, "Loopback0", if_type=24)]
        await monitoring._process_poll_result(host, _result(host_id, details), [])
        return host_id

    host_id = asyncio.run(_setup())
    listing = client.get(f"/api/monitoring/hosts/{host_id}/interfaces")
    assert listing.status_code == 200, listing.text
    rows = {r["name"]: r for r in listing.json()["interfaces"]}
    assert rows["Gi1/0/1"]["monitored"] is True
    assert rows["Loopback0"]["monitored"] is False and rows["Loopback0"]["skip_reason"] == "type"
    assert rows["Loopback0"]["if_type_name"] == "softwareLoopback"
    saved = client.put(
        f"/api/monitoring/hosts/{host_id}/interfaces",
        json={"if_name": "Loopback0", "monitored": True, "in_bandwidth_mbps": 10},
    )
    assert saved.status_code == 200, saved.text
    row = {r["name"]: r for r in saved.json()["interfaces"]}["Loopback0"]
    assert row["setting_monitored"] is True and row["in_bandwidth_mbps"] == 10
    bad = client.put(
        f"/api/monitoring/hosts/{host_id}/interfaces", json={"if_name": "Loopback0", "in_bandwidth_mbps": -1}
    )
    assert bad.status_code == 400
    assert client.get("/api/monitoring/hosts/999999/interfaces").status_code == 404
    refused = client.put("/api/admin/monitoring", json={**state.MONITORING_CONFIG, "interface_skip_types": "24"})
    assert refused.status_code == 400
    assert "interface_skip_types" in refused.text
