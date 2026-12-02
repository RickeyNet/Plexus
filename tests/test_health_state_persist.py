"""An open alert of the IPsec, layer 2 and QoS health reads survives a
restart (netcontrol/health_memory.py): it is neither raised again nor
cleared by the first polls after it, and it still clears when its condition
ends. A saved counter or streak too old to compare with is not put back.

A restart is simulated by dropping the modules' in-process memory and the
loaded flag (``_restart``); the ``health_memory`` table is kept and loaded
again. Invented peers and bridges in the documentation ranges; no device.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import netcontrol.routes.state as state
import pytest
from netcontrol import (
    health_checks,
    health_memory as hm,
    ipsec_health as ih,
    layer2_health as l2,
    poll_schedule,
    qos_health as qh,
    snmp_health as sh,
)

from snmp_health_fakes import Agent, add_host, evaluate, open_alerts, res
from test_layer2_health import bridge, stp_answers, stp_rows
from test_qos_health import IF_DETAILS, Clock, counter_rows, device, quiet

PEER = "198.51.100.7"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    _restart()
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    yield
    _restart()


def _restart() -> None:
    for module in (ih, l2, qh):
        module.forget_all()
    health_checks.forget_all()  # also forgets what health_memory loaded


async def _load() -> None:
    await hm.ensure_loaded()
    assert hm._LOADED


async def _alert_ids(host_id: int) -> dict[str, int]:
    return {key: int(alert["id"]) for key, alert in (await open_alerts(host_id)).items()}


# ── IPsec ────────────────────────────────────────────────────────────────────


async def test_an_ipsec_peer_down_across_a_restart_keeps_its_alert_and_clears(monkeypatch):
    async def _no_config(_host_id: int) -> dict:
        return {}

    monkeypatch.setattr(ih, "CONFIGURED_PEERS", _no_config)
    group_id, host_id = await add_host("cisco_xe", "192.0.2.181")
    await _load()
    index = ih.peer_index(PEER)

    def read(tunnels: dict, counters: dict | None = None) -> dict:
        return res(host_id, **{ih.RESULT_KEY: sh.select(ih.CHECK, ih.settle(host_id, tunnels, set(), {}, counters))})

    # Up and carrying traffic, then gone: down at the second poll.
    read({"1": index}, {"1": (10, 10, 0, 0)})
    read({"1": index}, {"1": (90, 90, 0, 0)})
    await evaluate(host_id, group_id, read({}))
    assert await evaluate(host_id, group_id, read({})) == 1
    key = ih.alert_key(host_id, PEER)
    before = await _alert_ids(host_id)
    assert key in before
    await hm.flush(host_id)

    _restart()
    await _load()
    assert ih._HOSTS[host_id].seen[index].at <= time.monotonic() and index in ih._HOSTS[host_id].pending
    # Still down at once (it was pending before the restart): no new alert.
    down = read({})
    assert [i["class"] for i in down[ih.RESULT_KEY]["items"]] == [sh.DOWN]
    await evaluate(host_id, group_id, down)  # the same open alert: not raised again
    assert (await _alert_ids(host_id))[key] == before[key]
    # Back up: cleared.
    await evaluate(host_id, group_id, read({"2": index}, {"2": (5, 5, 0, 0)}))
    assert key not in await open_alerts(host_id)


# ── Layer 2: a topology change storm ─────────────────────────────────────────


async def test_a_storm_open_across_a_restart_is_not_raised_again_and_clears(monkeypatch):
    group_id, host_id = await add_host("juniper_junos", "192.0.2.182")
    await _load()
    events: list[str] = []

    async def _event(_host_id, _instance, event_type, *_args):
        events.append(event_type)

    monkeypatch.setattr(l2, "_record_event", _event)
    agent = Agent(stp_rows(bridge(32769, 0x01)), stp_answers(1, 100))

    async def poll(changes: int) -> dict:
        agent.answers[l2.STP_TOP_CHANGES] = changes
        table = await l2.STP.read(agent.get, agent.walk, host_id)
        await hm.flush(host_id)
        return res(host_id, **{l2.STP_STORM.result_key: sh.select(l2.STP_STORM, table)})

    await poll(100)
    await evaluate(host_id, group_id, await poll(110))
    assert await evaluate(host_id, group_id, await poll(118)) == 1
    key = f"{host_id}:{l2.STP_STORM.metric}:0"
    before = await _alert_ids(host_id)
    assert key in before and events == ["topology_change_storm"]

    _restart()
    await _load()
    assert l2._STREAKS[host_id] == {"0": 2} and l2._COUNTS[host_id]["0"][0] == 118
    # Still storming: down at once, the same alert, no second storm event.
    storm = await poll(126)
    assert storm[l2.STP_STORM.result_key]["items"][0]["class"] == sh.DOWN
    await evaluate(host_id, group_id, storm)  # the same open alert: not raised again
    assert (await _alert_ids(host_id))[key] == before[key] and events == ["topology_change_storm"]
    # Calm: cleared, and the saved streak goes with it.
    await evaluate(host_id, group_id, await poll(127))
    assert key not in await open_alerts(host_id)
    assert ("stp_streak", "0") not in l2.MEMORY.dump(host_id)


def test_a_stale_topology_change_count_is_not_put_back(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 60)
    window = poll_schedule.FRESH_POLLS * 60
    now = time.monotonic()
    assert l2.MEMORY.restore(5, "stp_changes", "0", 40, now - window + 5)
    assert l2.MEMORY.restore(5, "stp_streak", "0", 1, now - window + 5)
    assert l2._COUNTS[5]["0"][0] == 40 and l2._STREAKS[5] == {"0": 1}
    # Older than a few poll intervals: the first poll only remembers.
    assert not l2.MEMORY.restore(6, "stp_changes", "0", 40, now - window - 5)
    assert not l2.MEMORY.restore(6, "stp_streak", "0", 1, now - window - 5)
    assert 6 not in l2._COUNTS and 6 not in l2._STREAKS


# ── QoS: drop streaks and counters ───────────────────────────────────────────

VOICE = "GigabitEthernet0/0/1:output:WAN-SHAPE/class-default/WAN-CHILD/VOICE"


@pytest.fixture
def clock(monkeypatch):
    for key in ("qos_monitoring_enabled", "qos_poll_interval_seconds", "qos_drop_consecutive", "qos_priority_classes"):
        monkeypatch.setitem(state.MONITORING_CONFIG, key, state.MONITORING_DEFAULTS[key])
    monkeypatch.setitem(state.MONITORING_CONFIG, "interval_seconds", 60)
    fake = Clock()
    monkeypatch.setattr(qh, "time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


def _voice_dropping(step: int) -> dict:
    counters = quiet(step)
    counters["100.400"] = (2_000_000 * step, 1_999_000 * step, 1_000 * step, 2 * step)
    return counters


async def _qos_poll(agent: Agent, clock: Clock, host_id: int, step: float = 300.0) -> dict:
    clock.at += step
    table = await qh.read_in_poll(host_id, "cisco_xe", agent.get, agent.walk_table, IF_DETAILS, now=clock.at)
    await hm.flush(host_id)
    return res(host_id, **{qh.RESULT_KEY: table})


async def _open_voice_alert(clock: Clock, address: str) -> tuple[int, int, Agent, str, dict[str, int]]:
    group_id, host_id = await add_host("cisco_xe", address)
    await _load()
    agent = device(quiet())
    await _qos_poll(agent, clock, host_id)
    for step in (1, 2):
        agent.rows.update(counter_rows(_voice_dropping(step + 1)))
        raised = await evaluate(host_id, group_id, await _qos_poll(agent, clock, host_id))
    key = f"{host_id}:{qh.ALERT_METRIC}:{VOICE}"
    before = await _alert_ids(host_id)
    assert raised == 1 and key in before
    return group_id, host_id, agent, key, before


async def test_a_qos_drop_alert_across_a_restart_is_kept_and_clears(clock):
    group_id, host_id, agent, key, before = await _open_voice_alert(clock, "192.0.2.183")

    _restart()
    await _load()
    assert qh._STREAKS[host_id][VOICE] == 2 and "100.400" in qh._COUNTERS[host_id]
    # The first read after the restart has rates against the saved counters
    # and carries the streak on: still alerting, not raised again.
    agent.rows.update(counter_rows(_voice_dropping(4)))
    result = await _qos_poll(agent, clock, host_id)
    voice = next(i for i in result[qh.RESULT_KEY]["items"] if i["class"] == "VOICE")
    assert voice["drop_bps"] is not None and voice["streak"] == 3 and voice["alerting"]
    await evaluate(host_id, group_id, result)  # the same open alert: not raised again
    assert (await _alert_ids(host_id))[key] == before[key]
    # No more drops: cleared.
    calm = _voice_dropping(4)
    calm = {k: (v[0] * 2, v[1] * 2, v[2], v[3]) for k, v in calm.items()}
    agent.rows.update(counter_rows(calm))
    await evaluate(host_id, group_id, await _qos_poll(agent, clock, host_id))
    assert key not in await open_alerts(host_id)


async def test_a_stale_qos_read_gives_no_rate_and_keeps_the_open_alert(clock):
    group_id, host_id, agent, key, before = await _open_voice_alert(clock, "192.0.2.184")

    _restart()
    # Down for longer than a few poll intervals: the saved read is dropped.
    clock.at += poll_schedule.FRESH_POLLS * 300.0 + 60.0
    await _load()
    assert host_id not in qh._COUNTERS and host_id not in qh._STREAKS
    agent.rows.update(counter_rows(_voice_dropping(9)))
    first = await _qos_poll(agent, clock, host_id)
    assert all(i["drop_bps"] is None for i in first[qh.RESULT_KEY]["items"])  # no delta over the downtime
    assert await evaluate(host_id, group_id, first) == 0
    # Still dropping while the streak builds again: kept, not cleared.
    agent.rows.update(counter_rows(_voice_dropping(10)))
    second = await _qos_poll(agent, clock, host_id)
    voice = next(i for i in second[qh.RESULT_KEY]["items"] if i["class"] == "VOICE")
    assert (voice["condition"], voice["streak"], voice["alerting"]) == (True, 1, False)
    assert await evaluate(host_id, group_id, second) == 0
    assert (await _alert_ids(host_id))[key] == before[key]


def test_the_qos_read_is_one_row_per_host():
    rows = {("read", "last")}
    qh._COUNTERS[3] = {"1.2": qh._Previous("P/C", qh.Counters(pre=1, post=1), 50.0)}
    qh._STREAKS[3] = {"Gi0/1:output:P/C": 1}
    assert set(qh.MEMORY.dump(3)) == rows
    assert "qos" in hm.PARTS and set(hm._host_rows(3, 0.0, 0.0)) == {("qos:read", "last")}
