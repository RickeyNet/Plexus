"""Critical interfaces and per-interface alert rules
(netcontrol/interface_rules.py and the poll path in
netcontrol/routes/monitoring.py).

* pure logic    - metric names, rule field validation, interface selection,
                  readings, dedup keys, the cap and the summary
* critical down - raise / resolve / admin down / missing / unflagged, the
                  automatic link mode, the per-host count alert setting
* dashboard     - the down interfaces a device row counts follow the setting
* rules         - one alert per interface, resolve paths, ``consecutive``
                  per interface, unread rates, the cap, held alerts
* API           - rule validation, the critical-interfaces endpoints
* rates         - computed once per poll and stored from that computation

Invented host names and documentation addresses only.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json

import netcontrol.app as app_module
import netcontrol.routes.metrics_engine as metrics_engine
import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import interface_rules as ir
from netcontrol.routes.topology import _normalize_iface

import pg_raw
from mcp_helpers import admin_client, user_client
from snmp_health_fakes import add_host, evaluate, open_alerts, res

UTIL = ir.UTILIZATION_METRIC
CRIT = ir.CRITICAL_DOWN_METRIC


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """Fresh streaks and critical cache, the default settings, no cooldown,
    and a notification hook that records."""
    sent: list[dict] = []

    async def _hook(alert: dict) -> None:
        sent.append(alert)

    monkeypatch.setattr(monitoring, "_RULE_STREAKS", {})
    monkeypatch.setattr(monitoring, "_INTERFACE_RULE_STREAKS", {})
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "all")
    monkeypatch.setitem(state.MONITORING_CONFIG, "critical_links_auto", False)
    monitoring.clear_critical_interface_cache()
    yield sent
    monitoring.clear_critical_interface_cache()


def _if(index: int, name: str, status: str = "up") -> dict:
    return {"if_index": index, "name": name, "status": status, "speed_mbps": 1000}


def _result(host_id: int, ifaces: list[dict], rates: dict | None = None, **overrides) -> dict:
    """A poll result that read ``ifaces``; ``rates``: ``if_rates``."""
    down = sum(1 for i in ifaces if i["status"] == "down")
    out = res(
        host_id,
        poll_status="ok",
        if_details=ifaces,
        if_down_count=down,
        if_up_count=sum(1 for i in ifaces if i["status"] == "up"),
        if_rates=rates or {},
    )
    out.update(overrides)
    return out


def _util(**by_index: float | None) -> dict:
    """``if_rates`` with a utilization per ``i<if_index>``."""
    return {int(k[1:]): {UTIL: v} for k, v in by_index.items()}


async def _flag(host_id: int, *names: str) -> None:
    await db.replace_critical_interfaces(host_id, list(names), created_by="tester")
    monitoring.clear_critical_interface_cache()


async def _rule(**fields) -> dict:
    values = {"name": "Uplink busy", "metric": UTIL, "operator": ">=", "value": 90.0, "cooldown_minutes": 0}
    values.update(fields)
    if ir.is_interface_metric(values["metric"]):
        values.setdefault("interface_scope", "all")
    rule_id = await db.create_alert_rule(**values)
    return await db.get_alert_rule(rule_id)


async def _all_alerts(host_id: int) -> dict[str, dict]:
    return {a["dedup_key"]: a for a in await db.get_monitoring_alerts(host_id=host_id)}


# ── Pure logic ───────────────────────────────────────────────────────────────


def test_metric_names():
    assert ir.INTERFACE_METRICS == (
        "if_down",
        "if_utilization_pct",
        "if_in_rate_bps",
        "if_out_rate_bps",
        "if_in_errors_rate",
        "if_out_errors_rate",
        "if_in_discards_rate",
        "if_out_discards_rate",
        "if_in_crc_errors_rate",
        "if_in_broadcast_pkts_rate",
        "if_out_broadcast_pkts_rate",
        "if_in_multicast_pkts_rate",
        "if_out_multicast_pkts_rate",
        "lacp_active_members",
        "if_utilization_p95",
        "if_days_to_threshold",
    )
    # The error rates are the names the poll stores as samples.
    assert ir.ERROR_RATE_METRICS == tuple(f"{m}_rate" for _f, m in db.INTERFACE_ERROR_COUNTERS)
    assert ir.CRITICAL_DOWN_METRIC == "interface_critical_down"
    assert not ir.is_interface_metric("interface_down")


def test_topology_uses_the_shared_normalizer():
    assert _normalize_iface is ir.normalize_interface_name
    assert ir.normalize_interface_name("GigabitEthernet1/0/1") == ir.normalize_interface_name("Gi1/0/1")
    assert ir.normalize_interface_name("TenGigabitEthernet1/1/1") == "te1/1/1"


@pytest.mark.parametrize(
    ("metric", "scope", "match", "expected"),
    [
        (UTIL, "", "", ("all", "")),
        (UTIL, None, None, ("all", "")),
        (UTIL, " Critical ", " Te* ", ("critical", "Te*")),
        ("if_down", "all", "x" * 128, ("all", "x" * 128)),
        ("cpu", "", "", ("", "")),
        ("cpu", None, None, ("", "")),
    ],
)
def test_rule_fields_valid(metric, scope, match, expected):
    assert ir.validate_rule_fields(metric, scope, match) == expected


@pytest.mark.parametrize(
    ("metric", "scope", "match", "reason"),
    [
        (UTIL, "some", "", "interface_scope must be one of"),
        (UTIL, "all", "x" * 129, "at most 128"),
        (UTIL, 1, "", "must be text"),
        ("cpu", "all", "", "apply only to the interface metrics"),
        ("cpu", "", "Te*", "apply only to the interface metrics"),
    ],
)
def test_rule_fields_invalid(metric, scope, match, reason):
    with pytest.raises(ValueError, match=reason):
        ir.validate_rule_fields(metric, scope, match)


def test_rule_selection():
    assert ir.rule_selects("all", "", "Gi1/0/1", False)
    assert not ir.rule_selects("critical", "", "Gi1/0/1", False)
    assert ir.rule_selects("critical", "", "Gi1/0/1", True)
    assert ir.rule_selects("all", "te*", "TenGigabitEthernet1/1/1", False)
    assert ir.rule_selects("all", "GigabitEthernet1/0/4?", "gigabitethernet1/0/47", False)
    assert not ir.rule_selects("all", "GigabitEthernet1/0/4?", "GigabitEthernet1/0/4", False)
    assert not ir.rule_selects("critical", "Te*", "Gi1/0/1", True)
    assert fnmatch.fnmatchcase("a", "a")  # fnmatch semantics


def test_readings():
    rates = {UTIL: 50.0, "if_in_errors_rate": None}
    assert ir.interface_reading("if_down", {"status": "down"}, None) == 1.0
    assert ir.interface_reading("if_down", {"status": "up"}, None) == 0.0
    assert ir.interface_reading("if_down", {"status": "admin_down"}, None) is ir.GONE
    assert ir.interface_reading(UTIL, {"status": "up"}, rates) == 50.0
    assert ir.interface_reading("if_in_errors_rate", {"status": "up"}, rates) is None
    assert ir.interface_reading(UTIL, {"status": "up"}, None) is None
    # Not up: no traffic, the condition is gone (not unread).
    assert ir.interface_reading(UTIL, {"status": "down"}, rates) is ir.GONE
    assert ir.interface_reading(UTIL, {"status": "admin_down"}, None) is ir.GONE


@pytest.mark.parametrize("name", ["Te1/1/1", "Gi1/0/1.100", "Serial0/0/0:1", "Port 1", "a:rule:3"])
def test_rule_alert_keys_round_trip(name):
    key = ir.interface_alert_key(7, UTIL, 12, name)
    assert ir.parse_rule_alert_key(key) == ir.RuleAlertKey(7, UTIL, 12, if_name=name)
    assert ir.parse_rule_alert_key(ir.rule_alert_key(7, "cpu", 12)) == ir.RuleAlertKey(7, "cpu", 12)
    summary = ir.parse_rule_alert_key(ir.summary_alert_key(7, UTIL, 12))
    assert summary == ir.RuleAlertKey(7, UTIL, 12, summary=True) and summary.per_interface
    assert ir.parse_rule_alert_key("7:interface_down:status") is None
    assert ir.parse_rule_alert_key(ir.critical_down_key(7, name)) is None


def test_flag_names_are_cleaned():
    assert ir.clean_flag_names([" Te1/1/1 ", "Po1", "Te1/1/1"]) == ["Te1/1/1", "Po1"]
    assert ir.clean_flag_names([]) == []
    for bad in ("Te1/1/1", [""], ["  "], ["x" * 129], [1], [None], ["Gi"] + [f"Gi{i}" for i in range(500)]):
        with pytest.raises(ValueError):
            ir.clean_flag_names(bad)
    assert len(ir.clean_flag_names([f"Gi{i}" for i in range(500)])) == 500


def test_critical_listing_marks_manual_and_link():
    critical = ir.build_critical_sets([(1, "Te1/1/1"), (1, "Gi1/0/1")], [(1, "GigabitEthernet1/0/1"), (1, "Gi1/0/48")])[
        1
    ]
    assert critical.is_critical("GigabitEthernet1/0/48") and critical.is_critical("gi1/0/1")
    assert not critical.is_critical("Gi1/0/2")
    assert critical.listing() == [
        {"if_name": "Gi1/0/1", "source": "manual"},
        {"if_name": "Gi1/0/48", "source": "link"},
        {"if_name": "Te1/1/1", "source": "manual"},
    ]
    # A link name is shown as the interface table spells it.
    spelled = critical.listing(["GigabitEthernet1/0/48"])
    assert {"if_name": "GigabitEthernet1/0/48", "source": "link"} in spelled


def test_the_cap_keeps_the_lowest_indexes():
    rule = {"id": 3, "name": "busy", "metric": UTIL, "operator": ">=", "value": 90.0}
    ifaces = [_if(i, f"Gi1/0/{i}") for i in range(40, 0, -1)]
    rates = {i: {UTIL: 95.0} for i in range(1, 41)}
    result = ir.evaluate_interface_rule(1, rule, ifaces, rates, ir.CriticalSet(), {}, lambda v, _o, t: v >= t)
    assert [name for name, _v in result.fire] == [f"Gi1/0/{i}" for i in range(1, ir.MAX_ALERTS_PER_RULE + 1)]
    assert result.extra == 40 - ir.MAX_ALERTS_PER_RULE
    assert ir.MAX_ALERTS_PER_RULE == 25


def test_messages_round_values():
    rule = {"name": "Uplink busy", "metric": UTIL, "operator": ">=", "value": 90.0}
    assert (
        ir.interface_rule_message(rule, "Te1/1/1", 93.2345)
        == "Rule 'Uplink busy': Te1/1/1 if_utilization_pct = 93.2 >= 90"
    )
    assert ir.format_value(0.01234) == "0.0123"
    assert "3 more interface(s)" in ir.summary_message(rule, 3)


# ── Critical interfaces ──────────────────────────────────────────────────────


async def test_a_critical_interface_down_raises_and_resolves(_fresh):
    group_id, host_id = await add_host("cisco_ios")
    await _flag(host_id, "Te1/1/1")
    key = f"{host_id}:{CRIT}:Te1/1/1"

    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1", "down"), _if(2, "Gi1/0/2", "down")]))
    alerts = await open_alerts(host_id)
    assert alerts[key]["severity"] == "critical" and alerts[key]["alert_type"] == "status"
    assert alerts[key]["message"] == "Critical interface Te1/1/1 is down"
    # Only the critical one gets an alert of its own.
    assert [k for k in alerts if CRIT in k] == [key]
    assert any(a["dedup_key"] == key for a in _fresh)

    # A failed poll and a poll without an interface table resolve nothing.
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1")], poll_status="error"))
    await evaluate(host_id, group_id, _result(host_id, []))
    assert key in await open_alerts(host_id)

    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1"), _if(2, "Gi1/0/2", "down")]))
    assert key not in await open_alerts(host_id)
    assert (await _all_alerts(host_id))[key]["acknowledged_by"] == "auto-resolved"


async def test_admin_down_resolves_and_missing_raises():
    group_id, host_id = await add_host("cisco_ios")
    await _flag(host_id, "Te1/1/1", "Po1")
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1", "down")]))
    alerts = await open_alerts(host_id)
    assert alerts[f"{host_id}:{CRIT}:Po1"]["message"] == "Critical interface Po1 is missing from the interface table"

    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1", "admin_down"), _if(5, "Po1")]))
    assert not [k for k in await open_alerts(host_id) if CRIT in k]


async def test_unflagging_resolves_at_the_next_poll():
    group_id, host_id = await add_host("cisco_ios")
    await _flag(host_id, "Te1/1/1")
    down = _result(host_id, [_if(1, "Te1/1/1", "down")])
    await evaluate(host_id, group_id, down)
    await _flag(host_id)
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1", "down")]))
    assert not [k for k in await open_alerts(host_id) if CRIT in k]


async def test_neighbor_links_are_critical_in_the_automatic_mode(monkeypatch):
    group_id, host_id = await add_host("cisco_ios", "192.0.2.91")
    peer_id = await db.add_host(group_id, "device-b", "192.0.2.92", "cisco_ios")
    for interface, target in (("GigabitEthernet1/0/1", peer_id), ("GigabitEthernet1/0/2", None)):
        await pg_raw.execute(
            "INSERT INTO topology_links (source_host_id, source_ip, source_interface, target_host_id, "
            "target_device_name, target_interface, protocol) VALUES ($1, $2, $3, $4, $5, $6, 'lldp')",
            host_id,
            "192.0.2.91",
            interface,
            target,
            "device-b" if target else "phone-1",
            "Gi0/1",
        )
    poll = _result(host_id, [_if(1, "Gi1/0/1", "down"), _if(2, "Gi1/0/2", "down")])
    await evaluate(host_id, group_id, poll)
    assert not [k for k in await open_alerts(host_id) if CRIT in k]

    monkeypatch.setitem(state.MONITORING_CONFIG, "critical_links_auto", True)
    monitoring.clear_critical_interface_cache()
    await evaluate(host_id, group_id, poll)
    # Only the link whose neighbor is an inventory host; spelled as ifName.
    assert [k for k in await open_alerts(host_id) if CRIT in k] == [f"{host_id}:{CRIT}:Gi1/0/1"]


async def test_the_count_alert_follows_its_setting(monkeypatch):
    group_id, host_id = await add_host("cisco_ios")
    count_key = f"{host_id}:interface_down:status"
    down = [_if(1, "Gi1/0/1", "down")]
    await evaluate(host_id, group_id, _result(host_id, down))
    assert count_key in await open_alerts(host_id)

    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "critical")
    # A poll without an interface table resolves nothing.
    await evaluate(host_id, group_id, _result(host_id, []))
    assert count_key in await open_alerts(host_id)
    await evaluate(host_id, group_id, _result(host_id, down))
    assert count_key not in await open_alerts(host_id)
    await evaluate(host_id, group_id, _result(host_id, down))
    assert count_key not in await open_alerts(host_id)


def test_critical_down_is_counted_per_host():
    critical = ir.build_critical_sets([(1, "Te1/1/1"), (2, "Po1")], [(1, "GigabitEthernet1/0/1")])
    down = [(1, "Te1/1/1"), (1, "Gi1/0/1"), (1, "Gi1/0/9"), (2, "Gi1/0/2"), (3, "Te1/1/1")]
    assert ir.count_critical_down(down, critical) == {1: 2}
    assert ir.count_critical_down([], critical) == {}


async def test_the_dashboard_count_follows_the_setting(monkeypatch):
    """``if_down_alert_count`` of a device row: every down interface with
    the scope ``all``, only the critical ones with ``critical``."""
    group_id, host_id = await add_host("cisco_ios")
    other_id = await db.add_host(group_id, "device-b", "192.0.2.91", "cisco_ios")
    table = [_if(1, "Te1/1/1", "down"), _if(2, "Gi1/0/2", "down"), _if(3, "Gi1/0/3", "down"), _if(4, "Gi1/0/4")]
    for host in (host_id, other_id):
        await db.create_monitoring_poll(host, if_up_count=1, if_down_count=3, if_details=json.dumps(table))
    await _flag(host_id, "Te1/1/1", "Gi1/0/4")

    async def _rows() -> dict[int, dict]:
        rows = await db.get_latest_monitoring_polls(limit=None)
        # A host monitored through its source has no interface counts.
        rows.append({"host_id": 999999, "if_down_count": None})
        scope = await monitoring.annotate_interface_down_scope(rows)
        assert scope == state.MONITORING_CONFIG["interface_down_alert_scope"]
        return {r["host_id"]: r for r in rows}

    rows = await _rows()
    assert rows[host_id]["if_down_alert_count"] == 3 and rows[other_id]["if_down_alert_count"] == 3
    assert rows[999999]["if_down_alert_count"] is None

    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "critical")
    asked: list[list[int]] = []
    read = db.list_down_interfaces

    async def _read(host_ids):
        asked.append(sorted(host_ids))
        return await read(host_ids)

    monkeypatch.setattr(db, "list_down_interfaces", _read)
    rows = await _rows()
    # Only the flagged interface that is down; the unused ports are not counted.
    assert rows[host_id]["if_down_alert_count"] == 1 and rows[host_id]["if_down_count"] == 3
    assert rows[other_id]["if_down_alert_count"] == 0
    assert rows[999999]["if_down_alert_count"] is None
    # The interface table is read only for the host with critical interfaces.
    assert asked == [[host_id]]
    assert await monitoring.annotate_interface_down_scope([]) == "critical"


def test_the_dashboard_carries_the_scope_and_the_scoped_count(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group_id, host_id = _host_via_api(admin, "crit-north", "192.0.2.103")
    table = [_if(1, "Te1/1/1", "down"), _if(2, "Gi1/0/2", "down")]

    asyncio.run(db.create_monitoring_poll(host_id, if_down_count=2, if_details=json.dumps(table)))
    flagged = admin.put(f"/api/monitoring/hosts/{host_id}/critical-interfaces", json={"if_names": ["Te1/1/1"]})
    assert flagged.status_code == 200, flagged.text

    def _device(client) -> tuple[str, dict]:
        app_module._dashboard_cache.clear()
        body = client.get("/api/dashboard").json()
        row = next(d for d in body["device_health"] if d["host_id"] == host_id)
        return body["monitoring"]["interface_down_alert_scope"], row

    scope, row = _device(admin)
    assert scope == "all" and row["if_down_alert_count"] == 2
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_down_alert_scope", "critical")
    scope, row = _device(admin)
    assert scope == "critical" and row["if_down_alert_count"] == 1 and row["if_down_count"] == 2

    # A caller limited to the group gets the same from the scoped dashboard.
    reader = user_client(admin, "crit-dash", features=["dashboard", "monitoring"], read_groups=[group_id])
    scope, row = _device(reader)
    assert scope == "critical" and row["if_down_alert_count"] == 1


def test_settings_are_validated():
    cfg = state._sanitize_monitoring_config({"interface_down_alert_scope": "Critical", "critical_links_auto": 1})
    assert cfg["interface_down_alert_scope"] == "critical" and cfg["critical_links_auto"] is True
    cfg = state._sanitize_monitoring_config({"interface_down_alert_scope": "some"})
    assert cfg["interface_down_alert_scope"] == "all" and cfg["critical_links_auto"] is False
    assert state.MONITORING_DEFAULTS["interface_down_alert_scope"] == "all"


# ── Per-interface rules ──────────────────────────────────────────────────────


async def test_a_rule_fires_per_interface_and_resolves():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule()
    ifaces = [_if(1, "Te1/1/1"), _if(2, "Te1/1/2")]
    key = ir.interface_alert_key(host_id, UTIL, rule["id"], "Te1/1/1")

    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=93.2345, i2=40.0)), [rule])
    alerts = await open_alerts(host_id)
    assert list(alerts) == [key]
    assert alerts[key]["message"] == "Rule 'Uplink busy': Te1/1/1 if_utilization_pct = 93.2 >= 90"
    assert alerts[key]["rule_id"] == rule["id"]

    # Back below the value.
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=10.0, i2=40.0)), [rule])
    assert await open_alerts(host_id) == {}

    # Down: no traffic, the alert resolves (not left open as unread).
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=95.0, i2=40.0)), [rule])
    assert key in await open_alerts(host_id)
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1", "down"), _if(2, "Te1/1/2")], {}), [rule])
    assert not [k for k in await open_alerts(host_id) if ":rule:" in k]


async def test_a_rule_resolves_when_its_match_no_longer_selects_the_interface():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule(interface_match="Te*")
    ifaces = [_if(1, "Te1/1/1"), _if(2, "Gi1/0/2")]
    busy = _util(i1=95.0, i2=95.0)
    await evaluate(host_id, group_id, _result(host_id, ifaces, busy), [rule])
    assert list(await open_alerts(host_id)) == [ir.interface_alert_key(host_id, UTIL, rule["id"], "Te1/1/1")]

    rule = {**rule, "interface_match": "Gi*"}
    await evaluate(host_id, group_id, _result(host_id, ifaces, busy), [rule])
    assert list(await open_alerts(host_id)) == [ir.interface_alert_key(host_id, UTIL, rule["id"], "Gi1/0/2")]

    # Critical scope: only the flagged interface.
    await _flag(host_id, "Te1/1/1")
    rule = {**rule, "interface_match": "", "interface_scope": "critical"}
    await evaluate(host_id, group_id, _result(host_id, ifaces, busy), [rule])
    assert list(await open_alerts(host_id)) == [ir.interface_alert_key(host_id, UTIL, rule["id"], "Te1/1/1")]

    # The interface left the table.
    await evaluate(host_id, group_id, _result(host_id, [_if(2, "Gi1/0/2")], busy), [rule])
    assert not [k for k in await open_alerts(host_id) if ":rule:" in k]


async def test_a_disabled_or_deleted_rule_resolves_its_interface_alerts():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule()
    busy = _result(host_id, [_if(1, "Te1/1/1")], _util(i1=95.0))
    await evaluate(host_id, group_id, busy, [rule])
    await evaluate(host_id, group_id, busy, [])
    [alert] = (await _all_alerts(host_id)).values()
    assert alert["acknowledged_by"] == db.RULE_REMOVED_RESOLVED_BY

    other = await _rule(name="other")
    await evaluate(host_id, group_id, busy, [other])
    assert await db.resolve_rule_alerts(other["id"]) == 1
    assert await open_alerts(host_id) == {}


async def test_a_rule_changed_to_a_whole_host_metric_resolves_its_interface_alerts():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule()
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1")], _util(i1=95.0)), [rule])
    changed = {**rule, "metric": "cpu", "interface_scope": "", "interface_match": ""}
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Te1/1/1")], _util(i1=95.0), cpu_percent=5.0), [changed])
    assert await open_alerts(host_id) == {}


async def test_consecutive_counts_per_interface():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule(consecutive=2)
    ifaces = [_if(1, "Te1/1/1"), _if(2, "Te1/1/2")]
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=95.0, i2=10.0)), [rule])
    assert await open_alerts(host_id) == {}
    # An unread value neither breaks nor extends the streak.
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=None, i2=10.0)), [rule])
    assert await open_alerts(host_id) == {}
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=95.0, i2=95.0)), [rule])
    assert list(await open_alerts(host_id)) == [ir.interface_alert_key(host_id, UTIL, rule["id"], "Te1/1/1")]
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=95.0, i2=95.0)), [rule])
    assert len(await open_alerts(host_id)) == 2


async def test_an_unread_rate_raises_and_resolves_nothing():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule()
    ifaces = [_if(1, "Te1/1/1")]
    # First poll of the interface: no rate.
    await evaluate(host_id, group_id, _result(host_id, ifaces, {}), [rule])
    assert await open_alerts(host_id) == {}
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=95.0)), [rule])
    assert len(await open_alerts(host_id)) == 1
    # A counter reset: the rate is not read, the alert stays.
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=None)), [rule])
    assert len(await open_alerts(host_id)) == 1
    # A failed poll changes nothing either.
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=5.0), poll_status="error"), [rule])
    assert len(await open_alerts(host_id)) == 1


async def test_a_per_interface_rule_fires_only_on_a_value_the_poll_read():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule(name="Uplink idle", operator="<", value=10.0)
    ifaces = [_if(1, "Te1/1/1")]
    # A failed poll, a poll without the interface table, an unread rate: nothing.
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=5.0), poll_status="error"), [rule])
    await evaluate(host_id, group_id, _result(host_id, [], {}), [rule])
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=None)), [rule])
    assert await open_alerts(host_id) == {}
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=5.0)), [rule])
    assert list(await open_alerts(host_id)) == [ir.interface_alert_key(host_id, UTIL, rule["id"], "Te1/1/1")]


async def test_if_down_rule_counts_admin_down_as_resolved():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule(name="port down", metric="if_down", value=1.0, interface_match="Gi1/0/*")
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Gi1/0/1", "down"), _if(2, "Te1/1/1", "down")]), [rule])
    assert set(await open_alerts(host_id)) == {
        f"{host_id}:interface_down:status",
        ir.interface_alert_key(host_id, "if_down", rule["id"], "Gi1/0/1"),
    }
    await evaluate(host_id, group_id, _result(host_id, [_if(1, "Gi1/0/1", "admin_down")]), [rule])
    assert await open_alerts(host_id) == {}


async def test_the_cap_and_the_summary_alert():
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule()
    ifaces = [_if(i, f"Gi1/0/{i}") for i in range(1, 31)]
    await evaluate(host_id, group_id, _result(host_id, ifaces, {i: {UTIL: 95.0} for i in range(1, 31)}), [rule])
    alerts = await open_alerts(host_id)
    summary = ir.summary_alert_key(host_id, UTIL, rule["id"])
    assert len(alerts) == ir.MAX_ALERTS_PER_RULE + 1
    assert "5 more interface(s)" in alerts[summary]["message"] and alerts[summary]["value"] == 5.0
    assert ir.interface_alert_key(host_id, UTIL, rule["id"], "Gi1/0/26") not in alerts

    # Back within the cap: the summary resolves.
    rates = {i: {UTIL: 95.0 if i <= 20 else 10.0} for i in range(1, 31)}
    await evaluate(host_id, group_id, _result(host_id, ifaces, rates), [rule])
    alerts = await open_alerts(host_id)
    assert len(alerts) == 20 and summary not in alerts

    # Removing the rule resolves every alert under it, the summary too.
    await evaluate(host_id, group_id, _result(host_id, ifaces, {i: {UTIL: 95.0} for i in range(1, 31)}), [rule])
    assert summary in await open_alerts(host_id)
    await evaluate(host_id, group_id, _result(host_id, ifaces, {}), [])
    assert await open_alerts(host_id) == {}


async def test_a_held_alert_clears_on_recovery(_fresh):
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule()
    ifaces = [_if(1, "Te1/1/1")]
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=95.0)), [rule])
    [alert] = (await open_alerts(host_id)).values()
    await db.acknowledge_monitoring_alert(alert["id"], "operator")
    sent = len(_fresh)

    # Still busy: counted on the acknowledged alert, no new alert.
    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=96.0)), [rule])
    [held] = (await _all_alerts(host_id)).values()
    assert held["acknowledged_by"] == "operator" and held["still_active"] == 1 and len(_fresh) == sent

    await evaluate(host_id, group_id, _result(host_id, ifaces, _util(i1=10.0)), [rule])
    [cleared] = (await _all_alerts(host_id)).values()
    assert cleared["cleared_at"] and cleared["still_active"] == 0


async def test_suppression_by_metric_holds_interface_alerts(monkeypatch):
    group_id, host_id = await add_host("cisco_ios")
    rule = await _rule()
    poll_id = await db.create_monitoring_poll(host_id)
    suppressions = [{"metric": UTIL, "host_id": host_id, "group_id": None}]
    await monitoring._evaluate_alerts_for_poll(
        _result(host_id, [_if(1, "Te1/1/1")], _util(i1=95.0)), poll_id, group_id, [rule], suppressions=suppressions
    )
    assert await open_alerts(host_id) == {}


# ── API ──────────────────────────────────────────────────────────────────────


def _host_via_api(admin, group: str, address: str) -> tuple[int, int]:
    gid = admin.post("/api/inventory", json={"name": group})
    assert gid.status_code == 201, gid.text
    group_id = int(gid.json()["id"])
    host = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": f"{group}-sw", "ip_address": address})
    assert host.status_code == 201, host.text
    return group_id, int(host.json()["id"])


def test_rule_api_validates_interface_fields(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    base = {"name": "busy", "metric": UTIL, "operator": ">=", "value": 90}
    created = admin.post("/api/monitoring/rules", json=base)
    assert created.status_code == 201, created.text
    rule = admin.get(f"/api/monitoring/rules/{created.json()['id']}").json()
    assert rule["interface_scope"] == "all" and rule["interface_match"] == ""

    for bad in (
        {**base, "interface_scope": "some"},
        {**base, "interface_match": "x" * 129},
        {**base, "metric": "cpu", "interface_scope": "all"},
        {**base, "metric": "cpu", "interface_match": "Te*"},
    ):
        resp = admin.post("/api/monitoring/rules", json=bad)
        assert resp.status_code == 400, (bad, resp.text)

    path = f"/api/monitoring/rules/{rule['id']}"
    updated = admin.put(path, json={"interface_scope": "critical", "interface_match": "Te*"}).json()
    assert updated["interface_scope"] == "critical" and updated["interface_match"] == "Te*"
    assert admin.put(path, json={"interface_scope": "nope"}).status_code == 400
    # Moved to a whole-host metric: both cleared.
    moved = admin.put(path, json={"metric": "cpu"}).json()
    assert moved["interface_scope"] == "" and moved["interface_match"] == ""
    assert admin.put(path, json={"interface_match": "Te*"}).status_code == 400
    # Back to an interface metric: the default scope.
    assert admin.put(path, json={"metric": "if_down"}).json()["interface_scope"] == "all"


def test_critical_interface_endpoints(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group_id, host_id = _host_via_api(admin, "crit-east", "192.0.2.101")
    path = f"/api/monitoring/hosts/{host_id}/critical-interfaces"

    assert admin.get(path).json() == {"host_id": host_id, "auto_links": False, "interfaces": []}
    saved = admin.put(path, json={"if_names": ["Te1/1/1", " Po1 ", "Te1/1/1"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["interfaces"] == [
        {"if_name": "Po1", "source": "manual"},
        {"if_name": "Te1/1/1", "source": "manual"},
    ]
    assert admin.get(path).json() == saved.json()

    for bad in ({}, {"if_names": "Te1/1/1"}, {"if_names": [""]}, {"if_names": ["x" * 129]}, {"if_names": [3]}, []):
        resp = admin.put(path, json=bad)
        assert resp.status_code == 400, (bad, resp.text)
    assert admin.put(path, json={"if_names": [f"Gi{i}" for i in range(501)]}).status_code == 400
    assert admin.get("/api/monitoring/hosts/999999/critical-interfaces").status_code == 404
    assert admin.put("/api/monitoring/hosts/999999/critical-interfaces", json={"if_names": []}).status_code == 404

    events = [e for e in admin.get("/api/admin/audit-events").json() if e["action"] == "critical_interfaces.updated"]
    assert events and events[0]["category"] == "monitoring"
    assert events[0]["detail"] == f"host_id={host_id} count=2" and "Te1/1/1" not in str(events)

    # Object scope: a reader of the group reads, cannot write; another
    # group's host is not found.
    _other_group, other_host = _host_via_api(admin, "crit-west", "192.0.2.102")
    reader = user_client(admin, "crit-reader", features=["monitoring", "monitoring.write"], read_groups=[group_id])
    assert reader.get(path).status_code == 200
    assert reader.put(path, json={"if_names": []}).status_code == 403
    assert reader.get(f"/api/monitoring/hosts/{other_host}/critical-interfaces").status_code == 404

    plain = user_client(admin, "crit-plain", features=["monitoring"])
    assert plain.put(path, json={"if_names": []}).status_code == 403

    assert admin.put(path, json={"if_names": []}).json()["interfaces"] == []


# ── Rates computed once ──────────────────────────────────────────────────────


async def test_rates_are_computed_once_and_stored_from_that(monkeypatch):
    group_id, host_id = await add_host("cisco_ios")
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    calls = {"traffic": 0, "errors": 0}
    traffic_reader, error_reader = db.get_interface_stats_for_host, db.get_interface_error_stats_for_host

    async def _traffic(hid):
        calls["traffic"] += 1
        return await traffic_reader(hid)

    async def _errors(hid):
        calls["errors"] += 1
        return await error_reader(hid)

    monkeypatch.setattr(db, "get_interface_stats_for_host", _traffic)
    monkeypatch.setattr(db, "get_interface_error_stats_for_host", _errors)

    seen: list[dict] = []
    evaluate_real = monitoring._evaluate_alerts_for_poll

    async def _spy(res_, *args, **kwargs):
        seen.append(dict(res_["if_rates"]))
        return await evaluate_real(res_, *args, **kwargs)

    monkeypatch.setattr(monitoring, "_evaluate_alerts_for_poll", _spy)

    def _full(k: int) -> dict:
        iface = {
            **_if(1, "Te1/1/1"),
            "in_octets": 1_000_000 * (k + 1),
            "out_octets": 500_000 * (k + 1),
            "in_errors": 10 * k,
            "out_errors": 0,
            "in_discards": 0,
            "out_discards": 0,
        }
        out = _result(host_id, [iface])
        out.pop("if_rates")
        out.update(
            memory_used_mb=None,
            memory_total_mb=None,
            uptime_seconds=None,
            if_admin_down=0,
            vpn_tunnels_up=0,
            route_count=0,
            route_snapshot="",
            poll_error="",
        )
        return out

    for k in range(3):
        await monitoring._process_poll_result(host, _full(k), [])
        # Each poll's previous counters are an interval old.
        for table in ("interface_stats", "interface_error_stats"):
            await pg_raw.execute(
                f"UPDATE {table} SET polled_at = (polled_at::timestamp - interval '300 seconds')::text, "  # noqa: S608
                "prev_polled_at = CASE WHEN prev_polled_at IS NULL THEN NULL "
                "ELSE (prev_polled_at::timestamp - interval '300 seconds')::text END WHERE host_id = $1",
                host_id,
            )
    assert calls == {"traffic": 3, "errors": 3}
    # Before the alert rules ran: none read at the first poll, the bit
    # rates from the second, the error rates from the third.
    assert seen[0][1][UTIL] is None and seen[0][1]["if_in_errors_rate"] is None
    assert seen[1][1][ir.IN_RATE_METRIC] is not None and seen[1][1]["if_in_errors_rate"] is None
    assert seen[2][1]["if_in_errors_rate"] is not None

    # The stored interface series and error samples are those rates.
    ts = await pg_raw.fetch("SELECT in_rate_bps FROM interface_ts WHERE host_id = $1 ORDER BY id", host_id)
    assert [r["in_rate_bps"] for r in ts][0] is None
    assert ts[-1]["in_rate_bps"] == pytest.approx(seen[2][1][ir.IN_RATE_METRIC])
    samples = await pg_raw.fetch(
        "SELECT value FROM metric_samples WHERE host_id = $1 AND metric_name = 'if_in_errors_rate'", host_id
    )
    assert [r["value"] for r in samples] == [pytest.approx(seen[2][1]["if_in_errors_rate"])]


async def test_store_functions_still_compute_their_own_rates():
    _group_id, host_id = await add_host("cisco_ios")
    details = [{**_if(1, "Gi1/0/1"), "in_octets": 100, "out_octets": 100}]
    assert await metrics_engine.store_interface_ts_from_poll(host_id, details) == 1
    assert await metrics_engine.store_interface_error_metrics_from_poll(host_id, details) == 0
    rates = await metrics_engine.compute_interface_rates(host_id, details)
    assert set(rates.rates[1]) == set(ir.TRAFFIC_METRICS) | set(ir.ERROR_RATE_METRICS)
    assert (await metrics_engine.compute_interface_rates(host_id, [])).rates == {}
