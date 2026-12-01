"""Polling is on from a new install, and the ping decides whether a host
with no other answer is down.

* defaults     - polling on, ``icmp_down_detection`` on; both can be saved off
* poll         - a host that gave no SNMP, SSH or API answer is failed when
                 the ping ran and got no reply; never on a ping that could not
                 run, with the setting off, or for a host another poller reads
* migration    - 0153 keeps polling off on an install that has hosts and never
                 saved its monitoring settings
"""

from __future__ import annotations

import importlib

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.database as db_module

pytest.importorskip("netmiko")

NO_REPLY = "host did not respond to ICMP"


def _ping(alive: bool, error: str = "") -> dict:
    return {
        "alive": alive,
        "rtt_ms": 4.2 if alive else None,
        "packet_loss_pct": 0.0 if alive else 100.0,
        "packets_sent": 3,
        "packets_received": 3 if alive else 0,
        "error": error,
    }


@pytest.fixture
def poll(monkeypatch):
    """Poll one invented host with a ping that gives ``answer`` and no
    OPNsense source; returns the poll result."""

    async def _no_api(host: dict, result: dict) -> bool:
        return False

    monkeypatch.setattr(monitoring, "ICMP_AVAILABLE", True)
    monkeypatch.setattr(monitoring.opnsense_health_poll, "add_to_poll", _no_api)
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_down_detection", True)

    async def _run(answer: dict, *, cred: dict | None = None, **host_fields) -> dict:
        async def _fake_ping(ip_address: str, **_kw) -> dict:
            return answer

        monkeypatch.setattr(monitoring, "ping_host", _fake_ping)
        host = {"id": 7301, "ip_address": "192.0.2.31", "hostname": "sw31", "device_type": "cisco_xe", **host_fields}
        monitoring._CLI_POLL_STATE.pop(host["id"], None)
        return await monitoring._poll_host_monitoring(host, cred, {"enabled": False})

    return _run


# ── Defaults ─────────────────────────────────────────────────────────────────


def test_polling_and_ping_down_detection_are_on_by_default():
    cfg = state._sanitize_monitoring_config(None)
    assert cfg["enabled"] is True
    assert cfg["icmp_down_detection"] is True


def test_both_can_be_saved_off():
    cfg = state._sanitize_monitoring_config({"enabled": False, "icmp_down_detection": False})
    assert cfg["enabled"] is False
    assert cfg["icmp_down_detection"] is False


# ── The poll ─────────────────────────────────────────────────────────────────


async def test_host_with_no_other_answer_is_down_when_the_ping_gets_no_reply(poll):
    result = await poll(_ping(False))
    assert result["poll_status"] == "error"
    assert result["poll_error"] == NO_REPLY
    assert result["icmp_alive"] is False and result["packet_loss_pct"] == 100.0


async def test_host_that_answers_the_ping_is_up(poll):
    result = await poll(_ping(True))
    assert result["poll_status"] == "ok" and result["poll_error"] == ""
    assert result["icmp_alive"] is True and result["response_time_ms"] == 4.2


async def test_ping_that_could_not_run_marks_nothing_down(poll):
    # A transport error (no permission to open the socket, a bad address):
    # the host was not asked, so it is not judged.
    result = await poll(_ping(False, error="Root privileges are required to create the socket"))
    assert result["poll_status"] == "ok"


async def test_setting_off_keeps_the_poll_ok(poll, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_down_detection", False)
    result = await poll(_ping(False))
    assert result["poll_status"] == "ok"


async def test_ping_only_host_is_down_whatever_the_setting(poll, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_down_detection", False)
    result = await poll(_ping(False), device_type="icmp_only")
    assert result["poll_status"] == "error" and result["poll_error"] == NO_REPLY


async def test_host_read_over_the_fdm_api_is_not_judged_by_the_ping(poll):
    result = await poll(_ping(False), device_type="cisco_ftd", fdm_api_enabled=1)
    assert result["poll_status"] == "ok"


async def test_host_whose_api_answered_is_up(poll, monkeypatch):
    async def _api_answered(host: dict, result: dict) -> bool:
        result["opnsense_health"] = {"cpu_percent": 3.0}
        return True

    monkeypatch.setattr(monitoring.opnsense_health_poll, "add_to_poll", _api_answered)
    result = await poll(_ping(False), device_type="opnsense")
    assert result["poll_status"] == "ok"


async def test_host_that_answered_ssh_is_up(poll, monkeypatch):
    import netmiko
    import routes.crypto

    class _Ssh:
        def enable(self) -> None:
            pass

        def send_command(self, command: str, read_timeout: float | None = None) -> str:
            return ""

        def disconnect(self) -> None:
            pass

    monkeypatch.setattr(netmiko, "ConnectHandler", lambda **_kw: _Ssh())
    monkeypatch.setattr(routes.crypto, "decrypt", lambda value: value)
    result = await poll(_ping(False), cred={"username": "svc", "password": "x", "secret": ""})
    assert result["poll_status"] == "ok"


def test_answer_from_snmp_counts(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_down_detection", True)
    host = {"id": 1, "device_type": "cisco_xe"}
    silent = {"cpu_percent": None, "memory_percent": None, "uptime_seconds": None, "if_up_count": 0, "if_details": []}
    assert monitoring._ping_decides_down(host, silent, cli_answered=False) is True
    for field, value in (
        ("cpu_percent", 4.0),
        ("memory_percent", 30.0),
        ("uptime_seconds", 12),
        ("if_up_count", 2),
        ("if_details", [{"if_index": 1, "status": "down"}]),
        ("ups", {"output_status": "online"}),
    ):
        assert monitoring._ping_decides_down(host, {**silent, field: value}, cli_answered=False) is False, field
    assert monitoring._ping_decides_down(host, silent, cli_answered=True) is False


# ── Migration 0153 ───────────────────────────────────────────────────────────


async def _migrate() -> dict | None:
    migration = importlib.import_module("routes.migrations.0153_keep_polling_off_on_existing_installs")
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    return await db_module.get_auth_setting("monitoring")


async def test_migration_keeps_polling_off_where_hosts_exist_and_nothing_was_saved():
    await db_module.init_db()
    group_id = await db_module.create_group("existing")
    await db_module.add_host(group_id, "edge-1", "192.0.2.10")
    stored = await _migrate()
    assert stored == {"enabled": False}
    assert state._sanitize_monitoring_config(stored)["enabled"] is False


async def test_migration_leaves_a_new_install_on_the_default():
    await db_module.init_db()
    assert await _migrate() is None
    assert state._sanitize_monitoring_config(None)["enabled"] is True


async def test_migration_leaves_saved_settings_alone():
    await db_module.init_db()
    group_id = await db_module.create_group("existing")
    await db_module.add_host(group_id, "edge-1", "192.0.2.10")
    saved = state._sanitize_monitoring_config({"enabled": True, "interval_seconds": 120})
    await db_module.set_auth_setting("monitoring", saved)
    assert await _migrate() == saved
