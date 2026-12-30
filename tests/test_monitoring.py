"""Tests for the monitoring alert pipeline.

Covers the logic layer that runs on every poll cycle:
  * _check_threshold / _metric_value_from_poll / _normalize_channel_ids
    (pure helpers)
  * create_monitoring_alert dedup semantics (bump vs new row, ack resets)
  * is_alert_suppressed scoping (host / group / metric / global / expiry)
  * _evaluate_alerts_for_poll built-in thresholds, rule scoping, suppression
  * _track_availability_from_poll transition recording
  * _run_alert_escalation timeout + per-rule overrides

Endpoint-level tests (auth, HTTP shapes) are a follow-up; this file targets
the background machinery that previously had zero coverage.
"""

from __future__ import annotations

import netcontrol.routes.state as state
import pytest
import routes.database as db_module
from netcontrol.routes.monitoring import (
    _check_threshold,
    _evaluate_alerts_for_poll,
    _metric_value_from_poll,
    _normalize_channel_ids,
    _run_alert_escalation,
    _track_availability_from_poll,
)

# ── Pure helpers (no DB) ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value,op,threshold,expected",
    [
        (90.0, ">=", 90.0, True),
        (89.9, ">=", 90.0, False),
        (91.0, ">", 90.0, True),
        (90.0, ">", 90.0, False),
        (10.0, "<=", 10.0, True),
        (9.0, "<", 10.0, True),
        (10.0, "<", 10.0, False),
        (5.0, "==", 5.0, True),
        (5.0, "!=", 5.0, False),
        (6.0, "!=", 5.0, True),
    ],
)
def test_check_threshold_operators(value, op, threshold, expected):
    assert _check_threshold(value, op, threshold) is expected


def test_check_threshold_none_value_never_triggers():
    assert _check_threshold(None, ">=", 0.0) is False


def test_check_threshold_unknown_operator_never_triggers():
    assert _check_threshold(100.0, "~=", 1.0) is False


def test_metric_value_from_poll_mapping():
    res = {
        "cpu_percent": 42.5,
        "memory_percent": None,
        "if_down_count": 3,
        "vpn_tunnels_down": 1,
        "route_count": 200,
        "if_up_count": 24,
        "uptime_seconds": None,
    }
    assert _metric_value_from_poll(res, "cpu") == 42.5
    assert _metric_value_from_poll(res, "memory") is None
    assert _metric_value_from_poll(res, "interface_down") == 3.0
    assert _metric_value_from_poll(res, "vpn_down") == 1.0
    assert _metric_value_from_poll(res, "route_count") == 200.0
    assert _metric_value_from_poll(res, "if_up") == 24.0
    # uptime None coerces to 0.0 rather than None
    assert _metric_value_from_poll(res, "uptime") == 0.0
    assert _metric_value_from_poll(res, "no_such_metric") is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, "[]"),
        ("", "[]"),
        ("1,2, 3", '["1", "2", "3"]'),
        ([1, 2], '["1", "2"]'),
        ({"not": "a list"}, "[]"),
        (["  7  ", ""], '["7"]'),
    ],
)
def test_normalize_channel_ids(raw, expected):
    assert _normalize_channel_ids(raw) == expected


# ── Shared DB fixture ────────────────────────────────────────────────────────


async def _init_clean_db():
    await db_module.init_db()
    group_id = await db_module.create_group("monitoring-test")
    host_id = await db_module.add_host(group_id, "sw1", "10.0.0.1")
    return group_id, host_id


async def _make_poll(host_id: int) -> int:
    """Insert a real monitoring_polls row; poll_id columns are FK-enforced."""
    return await db_module.create_monitoring_poll(host_id)


def _poll_result(host_id: int, **overrides) -> dict:
    base = {
        "host_id": host_id,
        "poll_status": "ok",
        "cpu_percent": 10.0,
        "memory_percent": 20.0,
        "if_up_count": 2,
        "if_down_count": 0,
        "if_details": [],
        "vpn_tunnels_down": 0,
        "vpn_details": [],
        "route_count": 0,
        "routes_read": True,
        "uptime_seconds": 1000,
    }
    base.update(overrides)
    return base


async def _backdate_alert(alert_id: int, minutes: int) -> None:
    conn = await db_module.get_db()
    try:
        await conn.execute(
            "UPDATE monitoring_alerts SET created_at = datetime('now', ?) WHERE id = ?",
            (f"-{minutes} minutes", alert_id),
        )
        await conn.commit()
    finally:
        await conn.close()


# ── Alert dedup ──────────────────────────────────────────────────────────────


async def test_alert_dedup_bumps_existing_unacked():
    _, host_id = await _init_clean_db()
    first = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 91%",
        dedup_key=f"{host_id}:cpu:threshold",
    )
    second = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 93%",
        dedup_key=f"{host_id}:cpu:threshold",
    )
    assert second == first
    alerts = await db_module.get_monitoring_alerts(host_id=host_id)
    assert len(alerts) == 1
    assert alerts[0]["occurrence_count"] == 2
    # Dedup bump carries the newest message forward.
    assert alerts[0]["message"] == "cpu 93%"


async def test_alert_dedup_resets_after_acknowledge():
    _, host_id = await _init_clean_db()
    key = f"{host_id}:cpu:threshold"
    first = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 91%",
        dedup_key=key,
    )
    await db_module.acknowledge_monitoring_alert(first, "operator")
    second = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 92%",
        dedup_key=key,
    )
    assert second != first
    alerts = await db_module.get_monitoring_alerts(host_id=host_id)
    assert len(alerts) == 2


# ── Suppression scoping ──────────────────────────────────────────────────────


async def test_suppression_host_scoped():
    group_id, host_id = await _init_clean_db()
    other_host = await db_module.add_host(group_id, "sw2", "10.0.0.2")
    await db_module.create_alert_suppression(
        name="quiet sw1",
        ends_at="2099-01-01T00:00:00",
        host_id=host_id,
    )
    assert await db_module.is_alert_suppressed(host_id, "cpu") is True
    assert await db_module.is_alert_suppressed(other_host, "cpu") is False


async def test_suppression_metric_scoped():
    _, host_id = await _init_clean_db()
    await db_module.create_alert_suppression(
        name="quiet cpu only",
        ends_at="2099-01-01T00:00:00",
        host_id=host_id,
        metric="cpu",
    )
    assert await db_module.is_alert_suppressed(host_id, "cpu") is True
    assert await db_module.is_alert_suppressed(host_id, "memory") is False


async def test_suppression_group_scoped():
    group_id, host_id = await _init_clean_db()
    await db_module.create_alert_suppression(
        name="quiet group",
        ends_at="2099-01-01T00:00:00",
        group_id=group_id,
    )
    assert await db_module.is_alert_suppressed(host_id, "cpu", group_id) is True
    # Without group context the group-scoped suppression does not apply.
    assert await db_module.is_alert_suppressed(host_id, "cpu") is False


async def test_suppression_global_blankets_everything():
    group_id, host_id = await _init_clean_db()
    await db_module.create_alert_suppression(
        name="maintenance",
        ends_at="2099-01-01T00:00:00",
    )
    assert await db_module.is_alert_suppressed(host_id, "cpu", group_id) is True
    assert await db_module.is_alert_suppressed(9999, "anything") is True


async def test_suppression_expired_does_not_apply():
    _, host_id = await _init_clean_db()
    await db_module.create_alert_suppression(
        name="ended yesterday",
        ends_at="2000-01-01T00:00:00",
        host_id=host_id,
    )
    assert await db_module.is_alert_suppressed(host_id, "cpu") is False


async def test_suppression_future_start_does_not_apply():
    _, host_id = await _init_clean_db()
    await db_module.create_alert_suppression(
        name="next week",
        ends_at="2099-01-02T00:00:00",
        starts_at="2099-01-01T00:00:00",
        host_id=host_id,
    )
    assert await db_module.is_alert_suppressed(host_id, "cpu") is False


# ── _evaluate_alerts_for_poll ────────────────────────────────────────────────


async def test_builtin_cpu_threshold_creates_alert(monkeypatch):
    group_id, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "cpu_threshold", 90)
    res = _poll_result(host_id, cpu_percent=92.0)
    created = await _evaluate_alerts_for_poll(res, poll_id=await _make_poll(host_id), group_id=group_id, rules=[])
    assert created == 1
    alerts = await db_module.get_monitoring_alerts(host_id=host_id)
    assert len(alerts) == 1
    assert alerts[0]["metric"] == "cpu"
    assert alerts[0]["severity"] == "warning"


async def test_builtin_cpu_95_is_critical(monkeypatch):
    group_id, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "cpu_threshold", 90)
    res = _poll_result(host_id, cpu_percent=97.0)
    await _evaluate_alerts_for_poll(res, poll_id=await _make_poll(host_id), group_id=group_id, rules=[])
    alerts = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alerts[0]["severity"] == "critical"


async def test_builtin_below_threshold_creates_nothing(monkeypatch):
    group_id, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "cpu_threshold", 90)
    monkeypatch.setitem(state.MONITORING_CONFIG, "memory_threshold", 90)
    res = _poll_result(host_id, cpu_percent=50.0, memory_percent=50.0)
    created = await _evaluate_alerts_for_poll(res, poll_id=await _make_poll(host_id), group_id=group_id, rules=[])
    assert created == 0
    assert await db_module.get_monitoring_alerts(host_id=host_id) == []


async def test_builtin_alert_respects_suppression(monkeypatch):
    group_id, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "cpu_threshold", 90)
    await db_module.create_alert_suppression(
        name="quiet",
        ends_at="2099-01-01T00:00:00",
        host_id=host_id,
    )
    res = _poll_result(host_id, cpu_percent=99.0)
    created = await _evaluate_alerts_for_poll(res, poll_id=await _make_poll(host_id), group_id=group_id, rules=[])
    assert created == 0
    assert await db_module.get_monitoring_alerts(host_id=host_id) == []


async def test_interface_down_builtin_alert():
    group_id, host_id = await _init_clean_db()
    res = _poll_result(
        host_id,
        if_down_count=1,
        if_details=[{"if_index": 1, "name": "Gi0/1", "status": "down"}],
    )
    created = await _evaluate_alerts_for_poll(res, poll_id=await _make_poll(host_id), group_id=group_id, rules=[])
    assert created == 1
    alerts = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alerts[0]["metric"] == "interface_down"
    assert "Gi0/1" in alerts[0]["message"]


def _rule(host_id=None, group_id=None, **overrides) -> dict:
    base = {
        "id": 1,
        "name": "high route count",
        "metric": "route_count",
        "operator": ">=",
        "value": 100.0,
        "severity": "warning",
        "rule_type": "threshold",
        "host_id": host_id,
        "group_id": group_id,
        "channel_ids": "",
    }
    base.update(overrides)
    return base


async def test_user_rule_fires_when_triggered():
    group_id, host_id = await _init_clean_db()
    # The alert row FK-references alert_rules, so the rule must really exist.
    rule_id = await db_module.create_alert_rule(
        name="high route count",
        metric="route_count",
        operator=">=",
        value=100.0,
    )
    res = _poll_result(host_id, route_count=150)
    created = await _evaluate_alerts_for_poll(
        res,
        poll_id=await _make_poll(host_id),
        group_id=group_id,
        rules=[_rule(id=rule_id)],
    )
    assert created == 1
    alerts = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alerts[0]["rule_id"] == rule_id
    assert alerts[0]["metric"] == "route_count"


async def test_user_rule_scoped_to_other_host_is_skipped():
    group_id, host_id = await _init_clean_db()
    res = _poll_result(host_id, route_count=150)
    created = await _evaluate_alerts_for_poll(
        res,
        poll_id=await _make_poll(host_id),
        group_id=group_id,
        rules=[_rule(host_id=host_id + 1)],
    )
    assert created == 0


async def test_user_rule_scoped_to_other_group_is_skipped():
    group_id, host_id = await _init_clean_db()
    res = _poll_result(host_id, route_count=150)
    created = await _evaluate_alerts_for_poll(
        res,
        poll_id=await _make_poll(host_id),
        group_id=group_id,
        rules=[_rule(group_id=group_id + 1)],
    )
    assert created == 0


async def test_user_rule_not_triggered_below_threshold():
    group_id, host_id = await _init_clean_db()
    res = _poll_result(host_id, route_count=50)
    created = await _evaluate_alerts_for_poll(
        res,
        poll_id=await _make_poll(host_id),
        group_id=group_id,
        rules=[_rule()],
    )
    assert created == 0


# ── Availability transitions ─────────────────────────────────────────────────


async def test_first_poll_records_unknown_to_up():
    _, host_id = await _init_clean_db()
    await _track_availability_from_poll(_poll_result(host_id), poll_id=await _make_poll(host_id))
    transitions = await db_module.get_availability_transitions(host_id=host_id)
    assert len(transitions) == 1
    assert transitions[0]["old_state"] == "unknown"
    assert transitions[0]["new_state"] == "up"


async def test_steady_state_records_no_transition():
    _, host_id = await _init_clean_db()
    await _track_availability_from_poll(_poll_result(host_id), poll_id=await _make_poll(host_id))
    await _track_availability_from_poll(_poll_result(host_id), poll_id=await _make_poll(host_id))
    transitions = await db_module.get_availability_transitions(host_id=host_id)
    assert len(transitions) == 1


async def test_host_down_records_up_to_down():
    _, host_id = await _init_clean_db()
    await _track_availability_from_poll(_poll_result(host_id), poll_id=await _make_poll(host_id))
    await _track_availability_from_poll(
        _poll_result(host_id, poll_status="error"),
        poll_id=await _make_poll(host_id),
    )
    transitions = await db_module.get_availability_transitions(host_id=host_id)
    states = [(t["old_state"], t["new_state"]) for t in transitions]
    assert ("up", "down") in states


async def test_interface_flap_records_transitions():
    _, host_id = await _init_clean_db()
    up = _poll_result(host_id, if_details=[{"if_index": 1, "name": "Gi0/1", "status": "up"}])
    down = _poll_result(host_id, if_details=[{"if_index": 1, "name": "Gi0/1", "status": "down"}])
    await _track_availability_from_poll(up, poll_id=await _make_poll(host_id))
    await _track_availability_from_poll(down, poll_id=await _make_poll(host_id))
    transitions = await db_module.get_availability_transitions(
        host_id=host_id,
        entity_type="interface",
    )
    states = [(t["old_state"], t["new_state"]) for t in transitions]
    assert ("unknown", "up") in states
    assert ("up", "down") in states


# ── Escalation ───────────────────────────────────────────────────────────────


async def test_stale_warning_escalates_to_critical(monkeypatch):
    _, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_after_minutes", 30)
    alert_id = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 91%",
        severity="warning",
    )
    await _backdate_alert(alert_id, minutes=60)
    escalated = await _run_alert_escalation()
    assert escalated == 1
    alerts = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alerts[0]["severity"] == "critical"
    assert alerts[0]["escalated"] == 1


async def test_fresh_warning_is_not_escalated(monkeypatch):
    _, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_after_minutes", 30)
    await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 91%",
        severity="warning",
    )
    assert await _run_alert_escalation() == 0


async def test_acknowledged_alert_is_not_escalated(monkeypatch):
    _, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_after_minutes", 30)
    alert_id = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 91%",
        severity="warning",
    )
    await _backdate_alert(alert_id, minutes=60)
    await db_module.acknowledge_monitoring_alert(alert_id, "operator")
    assert await _run_alert_escalation() == 0


async def test_escalation_disabled_does_nothing(monkeypatch):
    _, host_id = await _init_clean_db()
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", False)
    alert_id = await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric="cpu",
        message="cpu 91%",
        severity="warning",
    )
    await _backdate_alert(alert_id, minutes=600)
    assert await _run_alert_escalation() == 0


# ── SSH route table capture ──────────────────────────────────────────────────

_GLOBAL_TABLE = """\
Codes: L - local, C - connected, S - static
Gateway of last resort is 10.0.0.1 to network 0.0.0.0

S*    0.0.0.0/0 [1/0] via 10.0.0.1
C        10.1.10.0/24 is directly connected, Vlan10
"""

_VRF_TABLES = """\

Routing Table: GUEST
Codes: L - local, C - connected, S - static
Gateway of last resort is not set

C        10.99.0.0/30 is directly connected, GigabitEthernet1/0/2
"""


class _FakeSsh:
    """A netmiko connection that answers each command from ``outputs``."""

    def __init__(self, outputs: dict[str, str]):
        self.outputs = outputs
        self.sent: list[str] = []

    def enable(self) -> None:
        pass

    def send_command(self, command: str, read_timeout: float | None = None) -> str:
        self.sent.append(command)
        return self.outputs.get(command, "")

    def disconnect(self) -> None:
        pass


async def _poll_routes(monkeypatch, host_id: int, device_type: str, outputs: dict[str, str]):
    netmiko = pytest.importorskip("netmiko")
    import netcontrol.routes.monitoring as monitoring
    import routes.crypto

    fake = _FakeSsh(outputs)
    monkeypatch.setattr(netmiko, "ConnectHandler", lambda **_kw: fake)
    monkeypatch.setattr(routes.crypto, "decrypt", lambda value: value)
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_enabled", False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "collect_vpn", False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "collect_dhcp_pools", False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "collect_routes", True)
    monitoring._ROUTE_POLL_STATE.pop(host_id, None)
    host = {"id": host_id, "ip_address": "192.0.2.10", "hostname": "sw1", "device_type": device_type}
    cred = {"username": "admin", "password": "x", "secret": ""}
    result = await monitoring._poll_host_monitoring(host, cred, {"enabled": False})
    # The routing state read after a full route table (netcontrol/routing_state.py)
    # has its own test below: these are the route table's commands.
    routing_state = result.get("routing_state") or {}
    return [command for command in fake.sent if command not in routing_state], result


async def test_full_route_pull_adds_the_vrf_tables_on_ios(monkeypatch):
    outputs = {"show ip route": _GLOBAL_TABLE, "show ip route vrf *": _VRF_TABLES}
    sent, result = await _poll_routes(monkeypatch, 901, "cisco_xe", outputs)
    assert sent == ["show ip route summary", "show ip route", "show ip route vrf *"]
    assert result["route_snapshot"] == _GLOBAL_TABLE.strip() + "\n\n" + _VRF_TABLES.strip()
    # The route count stays the global table's.
    assert result["route_count"] == 2


async def test_full_route_pull_sends_each_platform_its_own_commands(monkeypatch):
    nxos_vrfs = (
        'IP Route Table for VRF "blue"\n10.1.0.0/24, ubest/mbest: 1/0\n    *via 10.0.0.1, Vlan10, [1/0], 1d, static'
    )
    sent, result = await _poll_routes(
        monkeypatch, 902, "cisco_nxos", {"show ip route": _GLOBAL_TABLE, "show ip route vrf all": nxos_vrfs}
    )
    assert sent == ["show ip route summary", "show ip route", "show ip route vrf all"]
    assert result["route_snapshot"] == _GLOBAL_TABLE.strip() + "\n\n" + nxos_vrfs
    # An ASA prints its table with ``show route`` and has no VRFs to list.
    sent, result = await _poll_routes(monkeypatch, 904, "cisco_asa", {"show route": _GLOBAL_TABLE})
    assert sent == ["show route summary", "show route"] and result["route_snapshot"] == _GLOBAL_TABLE.strip()
    # A FortiGate has no summary command: the whole table is read every tick.
    sent, result = await _poll_routes(
        monkeypatch, 905, "fortinet", {"get router info routing-table all": _GLOBAL_TABLE}
    )
    assert sent == ["get router info routing-table all"] and result["route_count"] == 2
    # A type without a driver is sent the IOS commands, as before.
    sent, _result = await _poll_routes(monkeypatch, 906, "hp_comware", {"show ip route": _GLOBAL_TABLE})
    assert sent == ["show ip route summary", "show ip route", "show ip route vrf *"]
    # AOS-CX has no summary command and prints its VRFs with ``all-vrfs``.
    sent, _result = await _poll_routes(monkeypatch, 907, "aruba_aoscx", {"show ip route": _GLOBAL_TABLE})
    assert sent == ["show ip route", "show ip route all-vrfs"]
    # An Instant On switch has no command line: no SSH session is opened.
    sent, result = await _poll_routes(monkeypatch, 908, "aruba_instant_on", {"show ip route": _GLOBAL_TABLE})
    assert sent == [] and result["route_snapshot"] == ""
    # A device that rejects the all-VRFs command keeps the global table alone.
    outputs = {"show ip route": _GLOBAL_TABLE, "show ip route vrf *": "% Invalid input detected at '^' marker."}
    _sent, rejected = await _poll_routes(monkeypatch, 903, "cisco_ios", outputs)
    assert rejected["route_snapshot"] == _GLOBAL_TABLE.strip()


async def test_full_route_pull_reads_the_routing_state_on_the_same_session(monkeypatch):
    from netcontrol.routes.monitoring import _process_poll_result

    group_id, host_id = await _init_clean_db()
    standby = "Vlan20 - Group 20\n  State is Active\n  Virtual IP address is 192.0.2.1\n  Priority 110\n"
    outputs = {"show ip route": _GLOBAL_TABLE, "show standby": standby}
    _sent, result = await _poll_routes(monkeypatch, host_id, "cisco_xe", outputs)
    # One session, after the route table: allow-listed show commands only.
    read = result["routing_state"]
    assert read["show standby"] == (standby, "") and "show etherchannel summary" in read
    assert all(command.startswith("show ") for command in read)
    await _process_poll_result(
        {"id": host_id, "hostname": "sw1", "group_id": group_id, "device_type": "cisco_xe"}, result, []
    )
    stored = await db_module.get_latest_routing_state(host_id)
    assert stored["gateway"]["status"] == "ok" and '"virtual_ip":"192.0.2.1"' in stored["gateway"]["state_json"]
    assert stored["pair"]["status"] == "unknown"


@pytest.mark.parametrize("device_type", ["paloalto_panos", "cisco_asa", "hp_comware"])
async def test_a_poll_of_a_platform_whose_routing_state_cannot_be_read_stores_it_as_unknown(monkeypatch, device_type):
    from netcontrol import routing_state
    from netcontrol.routes.monitoring import _process_poll_result

    group_id, host_id = await _init_clean_db()
    table_command = get_driver_route_table(device_type)
    sent, result = await _poll_routes(monkeypatch, host_id, device_type, {table_command: _GLOBAL_TABLE})
    # Nothing but the route table is asked of it: an empty read, not a missing one.
    assert result["routing_state"] == {} and all("route" in command for command in sent)
    host = {"id": host_id, "hostname": "sw1", "group_id": group_id, "device_type": device_type}
    await _process_poll_result(host, result, [])
    stored = await db_module.get_latest_routing_state(host_id)
    assert set(stored) == set(routing_state.KINDS)
    assert {(row["status"], row["reason"]) for row in stored.values()} == {("unknown", routing_state.NOT_ON_PLATFORM)}
    # The next poll finds the same and writes no second row.
    _sent, again = await _poll_routes(monkeypatch, host_id, device_type, {table_command: _GLOBAL_TABLE})
    await _process_poll_result(host, again, [])
    after = await db_module.get_latest_routing_state(host_id)
    assert {kind: row["id"] for kind, row in after.items()} == {kind: row["id"] for kind, row in stored.items()}


def get_driver_route_table(device_type: str) -> str:
    """The command that prints the route table of ``device_type`` in a poll."""
    from netcontrol.routes.monitoring import _route_table_commands

    return _route_table_commands(device_type).table


async def test_stored_route_capture_keeps_the_path_trace_limit(monkeypatch):
    from netcontrol.integrations.pathtrace.inventory import CAPTURE_LIMIT
    from netcontrol.routes.monitoring import _process_poll_result

    group_id, host_id = await _init_clean_db()
    many = "".join(f"C        10.{i // 256}.{i % 256}.0/24 is directly connected, Vlan{i}\n" for i in range(6000))
    outputs = {"show ip route": _GLOBAL_TABLE + many, "show ip route vrf *": _VRF_TABLES}
    _sent, result = await _poll_routes(monkeypatch, host_id, "cisco_ios", outputs)
    assert len(result["route_snapshot"]) > CAPTURE_LIMIT > 10000
    await _process_poll_result({"id": host_id, "hostname": "sw1", "group_id": group_id}, result, [])
    stored = await db_module.get_latest_route_snapshot(host_id)
    assert len(stored["routes_text"]) == CAPTURE_LIMIT
    # The poll row keeps its short preview.
    polls = await db_module.get_monitoring_poll_history(host_id, include_details=True)
    assert len(polls[0]["route_snapshot"]) == 5000


@pytest.mark.parametrize("device_type", ["apc_ups", "synology_dsm"])
async def test_poll_history_carries_the_device_type(device_type):
    """The device page picks the UPS or NAS status card, and shows **Type**,
    from the ``device_type`` of the newest poll it asks for."""
    group_id, _host_id = await _init_clean_db()
    host_id = await db_module.add_host(group_id, "host-a", "192.0.2.60", device_type)
    await _make_poll(host_id)
    for include_details in (True, False):
        (poll,) = await db_module.get_monitoring_poll_history(host_id, 1, include_details)
        assert poll["device_type"] == device_type


@pytest.mark.parametrize("vrf_name", ["", "blue"])
async def test_poll_history_carries_the_vrf(vrf_name):
    """The device page looks its subnet up in IPAM by the address and the
    ``vrf_name`` of the newest poll it asks for."""
    group_id, _host_id = await _init_clean_db()
    host_id = await db_module.add_host(group_id, "host-a", "192.0.2.60", vrf_name=vrf_name)
    await _make_poll(host_id)
    for include_details in (True, False):
        (poll,) = await db_module.get_monitoring_poll_history(host_id, 1, include_details)
        assert poll["vrf_name"] == vrf_name
