"""The status poll (netcontrol/status_poll.py): a ping and the interface
oper status between full polls; a change asks for a full poll of the host
at once, and a silent host is asked about until it is reported down.
One pass is tested, never the loop. Invented hosts and addresses only."""

from __future__ import annotations

import netcontrol.routes.state as state
import routes.database as db
from netcontrol import monitoring_repoll, status_poll
from netcontrol.status_poll import HostStatus, needs_full_poll


def setup_function():
    status_poll.forget()


def test_a_first_read_only_records():
    assert not needs_full_poll(1, HostStatus(alive=True, oper={"1": "up"}), 2)
    assert not needs_full_poll(1, HostStatus(alive=True, oper={"1": "up"}), 2)


def test_a_host_going_silent_is_asked_about_until_reported():
    needs_full_poll(1, HostStatus(alive=True), 2)
    assert needs_full_poll(1, HostStatus(alive=False), 2)  # the first failed poll
    assert needs_full_poll(1, HostStatus(alive=False), 2)  # the second: now reported down
    assert not needs_full_poll(1, HostStatus(alive=False), 2)
    assert needs_full_poll(1, HostStatus(alive=True), 2)  # back: polled at once
    assert not needs_full_poll(1, HostStatus(alive=True), 2)


def test_a_host_silent_at_the_first_read_is_left_to_its_polls():
    assert not needs_full_poll(1, HostStatus(alive=False), 2)
    assert not needs_full_poll(1, HostStatus(alive=False), 2)


def test_an_interface_change_asks_for_a_full_poll():
    needs_full_poll(1, HostStatus(alive=True, oper={"1": "up", "2": "up"}), 2)
    assert not needs_full_poll(1, HostStatus(alive=True, oper={"1": "up", "2": "up", "3": "down"}), 2)
    assert needs_full_poll(1, HostStatus(alive=True, oper={"1": "up", "2": "down", "3": "down"}), 2)
    # Nothing could tell (no ICMP, no SNMP): no decision.
    assert not needs_full_poll(1, HostStatus(alive=None), 2)


async def test_one_pass_reads_every_central_target_and_repolls_the_changed(monkeypatch):
    await db.init_db()
    group = await db.create_group("status-poll")
    host_id = await db.add_host(group, "device-a", "192.0.2.90", "cisco_ios", address_confirmed=True)
    other = await db.add_host(group, "device-b", "192.0.2.91", "cisco_ios", address_confirmed=True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, status_poll.INTERVAL_KEY, 60)
    answers = {host_id: True, other: True}
    read: list[int] = []

    async def _read(host, _snmp_cfg):
        read.append(int(host["id"]))
        return HostStatus(alive=answers[int(host["id"])])

    repolled: list[tuple[int, float, float]] = []

    def _repoll(host_id_, delay, *, min_interval=0.0):
        repolled.append((host_id_, delay, min_interval))
        return True

    monkeypatch.setattr(status_poll, "read_status", _read)
    monkeypatch.setattr(monitoring_repoll, "schedule_repoll", _repoll)
    first = await status_poll.run_pass()
    assert first == {"hosts": 2, "repolls": 0} and sorted(read) == sorted([host_id, other])
    answers[other] = False
    second = await status_poll.run_pass()
    assert second == {"hosts": 2, "repolls": 1}
    assert repolled == [(other, 0.0, 30.0)]

    # Off: nothing is read.
    monkeypatch.setitem(state.MONITORING_CONFIG, status_poll.INTERVAL_KEY, 0)
    read.clear()
    assert await status_poll.run_pass() == {"hosts": 0, "repolls": 0}
    assert read == []


async def test_read_status_tells_alive_from_ping_and_snmp(monkeypatch):
    from netcontrol.routes import icmp, snmp

    async def _ping(_ip, **_kw):
        return {"alive": False, "error": "", "rtt_ms": None, "packet_loss_pct": 100.0}

    async def _walk(_ip, _timeout, _cfg, oid, *_a, return_errors=False, **_kw):
        return {f"{oid}.1": 1, f"{oid}.2": 2}, None

    async def _secrets(cfg):
        return cfg

    monkeypatch.setattr(icmp, "ICMP_AVAILABLE", True)
    monkeypatch.setattr(icmp, "ping_host", _ping)
    monkeypatch.setattr(snmp, "PYSMNP_AVAILABLE", True)
    monkeypatch.setattr(snmp, "_snmp_walk", _walk)
    monkeypatch.setattr(snmp, "_resolve_snmp_secrets", _secrets)
    monkeypatch.setitem(state.MONITORING_CONFIG, "icmp_enabled", True)
    host = {"id": 1, "ip_address": "192.0.2.93", "device_type": "cisco_ios"}
    # No ping reply, but SNMP answers: alive, with each interface's state.
    status = await status_poll.read_status(host, {"enabled": True})
    assert status == HostStatus(alive=True, oper={"1": "up", "2": "down"})
    # No SNMP: the ping decides.
    status = await status_poll.read_status(host, {"enabled": False})
    assert status == HostStatus(alive=False, oper={})


async def test_read_status_shares_an_engine_for_v2c_but_never_for_v3(monkeypatch):
    from netcontrol.routes import icmp, snmp

    built: list[object] = []
    closed: list[object] = []
    used: list[object] = []

    class _Engine:
        def __init__(self):
            built.append(self)

        def close_dispatcher(self):
            closed.append(self)

    async def _walk(_ip, _timeout, _cfg, oid, *_a, engine=None, **_kw):
        used.append(engine)
        return {f"{oid}.1": 1}, None

    async def _secrets(cfg):
        return cfg

    monkeypatch.setattr(icmp, "ICMP_AVAILABLE", False)
    monkeypatch.setattr(snmp, "PYSMNP_AVAILABLE", True)
    monkeypatch.setattr(snmp, "SnmpEngine", _Engine)
    monkeypatch.setattr(snmp, "_snmp_walk", _walk)
    monkeypatch.setattr(snmp, "_resolve_snmp_secrets", _secrets)
    host = {"id": 1, "ip_address": "192.0.2.94", "device_type": "cisco_ios"}
    shared = _Engine()
    built.clear()
    await status_poll.read_status(host, {"enabled": True, "version": "2c"}, engine=shared)
    await status_poll.read_status(host, {"enabled": True, "version": "1"}, engine=shared)
    assert used == [shared, shared] and built == [] and closed == []
    # v3: its own engine, built and closed per device.
    await status_poll.read_status(host, {"enabled": True, "version": "3"}, engine=shared)
    assert len(built) == 1 and used[-1] is built[0] and closed == built
