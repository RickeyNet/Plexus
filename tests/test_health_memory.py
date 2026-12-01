"""The polled health checks' memory survives a restart
(netcontrol/health_memory.py, routes/db/health_memory.py).

A restart is simulated by ``health_checks.forget_all()``: the in-process
memory and the loaded flag are dropped, the table is kept, and the next
poll loads it. Invented peers and neighbors in the documentation ranges;
the poll runs against the test database. No device, SDK or network.
"""

from __future__ import annotations

import time

import routes.database as db
from netcontrol import ha_health as ha, health_checks, health_memory as hm, routing_health as rh, snmp_health as sh

from snmp_health_fakes import SYS_UPTIME, Agent, add_host, evaluate, open_alerts, poll

BGP4_STATE = rh.BGP4_PEERS.state_oid
BGP4_TRANS = rh.BGP4_PEERS.transitions_oid
OSPF_STATE = rh.OSPF_NBR_STATE
CFW = ha.CFW_HW_STATUS_VALUE
CFW_INFO = ha.CFW_HW_INFORMATION
CFW_DETAIL = ha.CFW_HW_STATUS_DETAIL
JNX = ha.JNX_REDUNDANCY_STATE


def _restart() -> None:
    health_checks.forget_all()


async def _stored(host_id: int) -> dict[tuple[str, str], str]:
    return {(r["scope"], r["item_key"]): r["value"] for r in await db.load_health_memory() if r["host_id"] == host_id}


async def _host(device_type: str) -> tuple[int, int, dict]:
    group_id, host_id = await add_host(device_type)
    return group_id, host_id, {**(await db.get_host(host_id)), "group_id": group_id}


# ── The restart behaviours ───────────────────────────────────────────────────


async def test_a_bgp_peer_down_across_a_restart_still_alerts(monkeypatch):
    group_id, host_id, host = await _host("linux_host")
    agent = Agent({f"{SYS_UPTIME}.0": 4200, f"{BGP4_STATE}.192.0.2.1": 6})
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    assert await _stored(host_id) == {("bgp_peer:bgp4_mib", "192.0.2.1"): "null"}
    _restart()
    # The router reloaded too: its counter is 0, so only Plexus's memory
    # says the peer was ever up.
    agent.rows[f"{BGP4_STATE}.192.0.2.1"] = 1
    agent.answers[f"{BGP4_TRANS}.192.0.2.1"] = 0
    result = await poll(monkeypatch, host, agent)
    assert [i["class"] for i in result["bgp_health"]["items"]] == [sh.DOWN]
    assert await evaluate(host_id, group_id, result) == 1
    assert list(await open_alerts(host_id)) == [f"{host_id}:bgp_peer_down:192.0.2.1"]


async def test_an_ha_peer_down_across_a_restart_still_alerts(monkeypatch):
    group_id, host_id, host = await _host("juniper_junos")
    agent = Agent({f"{SYS_UPTIME}.0": 4200, f"{JNX}.9.1.0.0": 2, f"{JNX}.9.2.0.0": 3})  # master, backup
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    _restart()
    # Disabled: a fault only for a routing engine seen working.
    agent.rows[f"{JNX}.9.2.0.0"] = 4
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    assert list(await open_alerts(host_id)) == [f"{host_id}:ha_peer_down:6.9.2.0.0"]


async def test_a_gone_neighbor_keeps_its_alert_across_a_restart(monkeypatch):
    group_id, host_id, host = await _host("linux_host")
    agent = Agent({f"{SYS_UPTIME}.0": 1, f"{OSPF_STATE}.192.0.2.9.0": 8, f"{OSPF_STATE}.192.0.2.10.0": 8})
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    del agent.rows[f"{OSPF_STATE}.192.0.2.9.0"]
    for _ in range(2):
        await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    assert list(await open_alerts(host_id)) == [f"{host_id}:ospf_neighbor_down:192.0.2.9.0"]
    _restart()
    result = await poll(monkeypatch, host, agent)
    gone = next(i for i in result["ospf_health"]["items"] if i["index"] == "192.0.2.9.0")
    # Pending before the restart too: down at once, not passing.
    assert (gone["class"], gone["status"]) == (sh.DOWN, rh.OSPF_GONE_STATUS)
    await evaluate(host_id, group_id, result)
    assert list(await open_alerts(host_id)) == [f"{host_id}:ospf_neighbor_down:192.0.2.9.0"]
    # Back: resolved, and the stored rows follow.
    agent.rows[f"{OSPF_STATE}.192.0.2.9.0"] = 8
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    assert await open_alerts(host_id) == {}
    assert not any(scope == "ospf_neighbor:pending" for scope, _key in await _stored(host_id))


async def test_a_role_change_across_a_restart_is_reported(monkeypatch):
    group_id, host_id, host = await _host("cisco_asa")
    agent = Agent({f"{SYS_UPTIME}.0": 4200, f"{CFW}.4": 2, f"{CFW}.6": 9, f"{CFW}.7": 10})
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    _restart()
    agent.rows.update({f"{CFW}.6": 10, f"{CFW}.7": 9})
    result = await poll(monkeypatch, host, agent)
    assert result[ha.ROLE_CHANGES_KEY] == [
        {"name": "Primary unit", "from": "active", "to": "standby"},
        {"name": "Secondary unit", "from": "standby", "to": "active"},
    ]
    await evaluate(host_id, group_id, result)
    assert f"{host_id}:ha_role_change:event" in await open_alerts(host_id)


# ── Write volume ─────────────────────────────────────────────────────────────


async def test_a_second_identical_poll_writes_nothing(monkeypatch):
    _group_id, host_id, host = await _host("cisco_asa")
    writes: list[tuple[list, list]] = []
    save = db.save_health_memory

    async def counting(upserts, deletes=()):
        writes.append((list(upserts), list(deletes)))
        return await save(upserts, deletes)

    monkeypatch.setattr(hm.db, "save_health_memory", counting)
    agent = Agent({f"{SYS_UPTIME}.0": 4200, f"{CFW}.4": 2, f"{CFW}.6": 9, f"{CFW}.7": 3})
    agent.answers = {f"{CFW_INFO}.7": "Secondary unit", f"{CFW_DETAIL}.7": "Failed"}
    await poll(monkeypatch, host, agent)
    assert len(writes) == 1
    assert {(scope, key) for _h, scope, key, _v, _t in writes[0][0]} == {
        ("ha:cisco_firewall_failover:seen", "4"),
        ("ha:cisco_firewall_failover:seen", "6"),
        ("ha:cisco_firewall_failover:role", "6"),
    }
    await poll(monkeypatch, host, agent)
    assert len(writes) == 1
    # A change writes the changed rows only.
    agent.rows[f"{CFW}.7"] = 10
    await poll(monkeypatch, host, agent)
    assert len(writes) == 2
    assert {(scope, key) for _h, scope, key, _v, _t in writes[1][0]} == {
        ("ha:cisco_firewall_failover:seen", "7"),
        ("ha:cisco_firewall_failover:role", "7"),
    }


async def test_last_seen_is_written_again_after_an_hour(monkeypatch):
    _group_id, host_id = await add_host("linux_host")
    await hm.ensure_loaded()
    table = {"source": "ospf_mib", "vendor": "OSPF-MIB", "items": [_ospf_item("192.0.2.9.0")]}
    now = time.monotonic()
    rh.settle_ospf(host_id, table, now)
    assert await hm.flush(host_id) == 1
    rh.settle_ospf(host_id, {**table, "items": [_ospf_item("192.0.2.9.0")]}, now + 600)
    assert await hm.flush(host_id) == 0
    rh.settle_ospf(host_id, {**table, "items": [_ospf_item("192.0.2.9.0")]}, now + hm.REFRESH_SECONDS + 1)
    assert await hm.flush(host_id) == 1


def _ospf_item(index: str) -> dict:
    return {"index": index, "kind": rh.KIND_OSPF, "name": f"OSPF neighbor {index}", "model": "", "class": sh.OK}


# ── Loading ──────────────────────────────────────────────────────────────────


async def test_expired_rows_are_dropped_from_the_table_at_load():
    _group_id, host_id = await add_host("linux_host")
    old = time.time() - rh.NEIGHBOR_MEMORY_SECONDS - 60
    await db.save_health_memory(
        [
            (host_id, "ospf_neighbor:seen", "192.0.2.9.0", '["OSPF neighbor 192.0.2.9","router ID 192.0.2.9"]', old),
            (host_id, "ospf_neighbor:seen", "192.0.2.10.0", '["OSPF neighbor 192.0.2.10",""]', time.time()),
            (host_id, "ha:cisco_rf_peer:seen", "0", '"Redundancy peer"', old),
            (host_id, "no_such_memory:seen", "1", "null", time.time()),
        ]
    )
    await hm.ensure_loaded()
    assert set(rh._OSPF_MEMORY.seen[host_id]) == {"192.0.2.10.0"}
    # A week's memory for HA: the same day-old row is kept there.
    assert ha._SEEN[(host_id, "cisco_rf_peer")]["0"][0] == "Redundancy peer"
    assert set(await _stored(host_id)) == {
        ("ospf_neighbor:seen", "192.0.2.10.0"),
        ("ha:cisco_rf_peer:seen", "0"),
    }


async def test_forget_all_keeps_the_table_and_memory_seen_since_wins(monkeypatch):
    _group_id, host_id = await add_host("linux_host")
    await db.save_health_memory([(host_id, "ha:cisco_rf_peer:role", "0", '"standby"', time.time())])
    _restart()
    assert await _stored(host_id) != {}
    # The process saw the peer before the load: its memory is newer.
    ha._ROLES[(host_id, "cisco_rf_peer")] = {"0": "active"}
    await hm.ensure_loaded()
    assert ha._ROLES[(host_id, "cisco_rf_peer")] == {"0": "active"}
    await hm.ensure_loaded()  # once per process
    assert await hm.flush(host_id) == 1
    assert (await _stored(host_id))[("ha:cisco_rf_peer:role", "0")] == '"active"'


async def test_a_failed_load_is_tried_again_and_nothing_is_flushed_before(monkeypatch):
    _group_id, host_id = await add_host("linux_host")

    async def broken():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(hm.db, "load_health_memory", broken)
    await hm.ensure_loaded()
    rh._BGP_SEEN_UP[host_id] = {("bgp4_mib", "192.0.2.1")}
    assert await hm.flush(host_id) == 0
    monkeypatch.undo()
    await hm.ensure_loaded()
    assert await hm.flush(host_id) == 1


async def test_a_host_deleted_is_skipped_and_its_rows_go_with_it():
    _group_id, host_id = await add_host("linux_host")
    await hm.ensure_loaded()
    rh._BGP_SEEN_UP[host_id] = {("bgp4_mib", "192.0.2.1")}
    rh._BGP_SEEN_UP[host_id + 1000] = {("bgp4_mib", "192.0.2.2")}
    assert await hm.flush(host_id) == 1
    assert await hm.flush(host_id + 1000) == 1  # given, not stored: no such host
    assert {r["host_id"] for r in await db.load_health_memory()} == {host_id}
    await db.remove_host(host_id)
    assert await db.load_health_memory() == []
