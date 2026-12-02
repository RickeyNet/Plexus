"""QoS policy monitoring (netcontrol/qos_health.py: CISCO-CLASS-BASED-QOS-MIB
class statistics, drop alerts, samples; netcontrol/routes/qos.py: the API).

Invented walks in the MIB's shape: cbQosServicePolicyTable rows indexed by
cbQosPolicyIndex, cbQosObjectsTable / cbQosCMStatsTable / queueing and
police statistics indexed by cbQosPolicyIndex.cbQosObjectsIndex, the
configuration tables by cbQosConfigIndex. Invented names and documentation
addresses only. No device.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import health_checks, qos_health as qh, snmp_health as sh

from mcp_helpers import admin_client, user_client
from snmp_health_fakes import Agent, add_host, evaluate, open_alerts, res

WAN = 1
LAN = 2
IF_DETAILS = [
    {"if_index": WAN, "name": "GigabitEthernet0/0/1", "status": "up"},
    {"if_index": LAN, "name": "GigabitEthernet0/0/2", "status": "up"},
]

# Configuration indexes (cbQosConfigIndex) of the invented device.
CFG_PM_SHAPE, CFG_PM_CHILD, CFG_PM_IN, CFG_PM_COPP = 1001, 1002, 1003, 1004
CFG_CM_DEFAULT, CFG_CM_VOICE, CFG_CM_BULK, CFG_CM_SCAVENGER, CFG_CM_COPP = 2001, 2002, 2003, 2004, 2005
CFG_Q_PRIORITY, CFG_Q_DEFAULT, CFG_Q_BULK = 4001, 4002, 4003

# (policy index, object index, config index, type, parent object index)
OBJECTS = [
    # Output on the WAN interface: a shaper (class-default) with a child policy.
    (100, 100, CFG_PM_SHAPE, qh.OBJ_POLICYMAP, 0),
    (100, 200, CFG_CM_DEFAULT, qh.OBJ_CLASSMAP, 100),
    (100, 201, 6001, 6, 200),  # trafficShaping
    (100, 300, CFG_PM_CHILD, qh.OBJ_POLICYMAP, 200),
    (100, 400, CFG_CM_VOICE, qh.OBJ_CLASSMAP, 300),
    (100, 401, CFG_Q_PRIORITY, qh.OBJ_QUEUEING, 400),
    (100, 402, 7001, qh.OBJ_POLICE, 400),
    (100, 403, 3001, 3, 400),  # matchStatement
    (100, 500, CFG_CM_DEFAULT, qh.OBJ_CLASSMAP, 300),
    (100, 501, CFG_Q_DEFAULT, qh.OBJ_QUEUEING, 500),
    (100, 600, CFG_CM_BULK, qh.OBJ_CLASSMAP, 300),
    (100, 601, CFG_Q_BULK, qh.OBJ_QUEUEING, 600),
    # Input on the WAN interface: a flat policy.
    (110, 110, CFG_PM_IN, qh.OBJ_POLICYMAP, 0),
    (110, 111, CFG_CM_SCAVENGER, qh.OBJ_CLASSMAP, 110),
    (110, 112, CFG_CM_DEFAULT, qh.OBJ_CLASSMAP, 110),
    # The control plane: not read.
    (120, 120, CFG_PM_COPP, qh.OBJ_POLICYMAP, 0),
    (120, 121, CFG_CM_COPP, qh.OBJ_CLASSMAP, 120),
]
# cbQosPolicyIndex: (ifIndex, direction, ifType)
POLICIES = {100: (WAN, 2, 1), 110: (WAN, 1, 1), 120: (0, 1, qh.IF_TYPE_CONTROL_PLANE)}
POLICY_NAMES = {CFG_PM_SHAPE: "WAN-SHAPE", CFG_PM_CHILD: "WAN-CHILD", CFG_PM_IN: "WAN-IN", CFG_PM_COPP: "COPP"}
CLASS_NAMES = {
    CFG_CM_DEFAULT: "class-default",
    CFG_CM_VOICE: "VOICE",
    CFG_CM_BULK: "BULK-DATA",
    CFG_CM_SCAVENGER: "SCAVENGER",
    CFG_CM_COPP: "COPP-ICMP",
}
PRIORITY = {CFG_Q_PRIORITY: 1, CFG_Q_DEFAULT: 2, CFG_Q_BULK: 2}
CLASS_INSTANCES = ["100.200", "100.400", "100.500", "100.600", "110.111", "110.112", "120.121"]


def config_rows(objects=OBJECTS, policies=POLICIES) -> dict:
    rows: dict = {}
    for pidx, (if_index, direction, if_type) in policies.items():
        rows[f"{qh.SP_IF_TYPE}.{pidx}"] = if_type
        rows[f"{qh.SP_DIRECTION}.{pidx}"] = direction
        rows[f"{qh.SP_IF_INDEX}.{pidx}"] = if_index
    for pidx, oidx, cfg, kind, parent in objects:
        rows[f"{qh.OBJ_CONFIG_INDEX}.{pidx}.{oidx}"] = cfg
        rows[f"{qh.OBJ_TYPE}.{pidx}.{oidx}"] = kind
        rows[f"{qh.OBJ_PARENT}.{pidx}.{oidx}"] = parent
    for cfg, name in POLICY_NAMES.items():
        rows[f"{qh.POLICY_MAP_NAME}.{cfg}"] = name
    for cfg, name in CLASS_NAMES.items():
        rows[f"{qh.CLASS_MAP_NAME}.{cfg}"] = name
    for cfg, value in PRIORITY.items():
        rows[f"{qh.QUEUEING_PRIORITY_ENABLED}.{cfg}"] = value
    return rows


def counter_rows(counters: dict[str, tuple[int, int, int, int]], queues=None, police=None) -> dict:
    """``counters``: ``{class instance: (pre bytes, post bytes, drop bytes,
    drop packets)}``; ``queues``: ``{queueing instance: (depth, discards)}``;
    ``police``: ``{police instance: (conformed, exceeded, violated)}``."""
    rows: dict = {}
    for instance, (pre, post, drop_bytes, drop_pkts) in counters.items():
        rows[f"{qh.CM_PRE_POLICY_BYTE64}.{instance}"] = pre
        rows[f"{qh.CM_POST_POLICY_BYTE64}.{instance}"] = post
        rows[f"{qh.CM_DROP_BYTE64}.{instance}"] = drop_bytes
        rows[f"{qh.CM_DROP_PKT64}.{instance}"] = drop_pkts
        rows[f"{qh.CM_NO_BUF_DROP_PKT64}.{instance}"] = 0
    for instance, (depth, discards) in (queues or {}).items():
        rows[f"{qh.QUEUE_CURRENT_DEPTH}.{instance}"] = depth
        rows[f"{qh.QUEUE_DISCARD_PKT64}.{instance}"] = discards
    for instance, (conformed, exceeded, violated) in (police or {}).items():
        rows[f"{qh.POLICE_CONFORMED_BYTE64}.{instance}"] = conformed
        rows[f"{qh.POLICE_EXCEEDED_BYTE64}.{instance}"] = exceeded
        rows[f"{qh.POLICE_VIOLATED_BYTE64}.{instance}"] = violated
    return rows


def quiet(scale: int = 1) -> dict[str, tuple[int, int, int, int]]:
    """Every class's counters with traffic and no drop."""
    return {i: (1_000_000 * scale, 1_000_000 * scale, 0, 0) for i in CLASS_INSTANCES}


def device(counters, queues=None, police=None, *, objects=OBJECTS, policies=POLICIES) -> Agent:
    rows = {**config_rows(objects, policies), **counter_rows(counters, queues, police)}
    return Agent(rows, answers=dict(rows))


class Clock:
    def __init__(self, at: float = 10_000.0):
        self.at = at

    def monotonic(self) -> float:
        return self.at


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    qh.forget_all()
    health_checks.forget_all()
    clock = Clock()
    monkeypatch.setattr(qh, "time", SimpleNamespace(monotonic=clock.monotonic))
    for key in (
        "qos_monitoring_enabled",
        "qos_poll_interval_seconds",
        "qos_max_classes",
        "qos_drop_pct_threshold",
        "qos_drop_min_bps",
        "qos_drop_consecutive",
        "qos_priority_classes",
        "qos_alert_class_default",
    ):
        monkeypatch.setitem(state.MONITORING_CONFIG, key, state.MONITORING_DEFAULTS[key])
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    yield clock
    qh.forget_all()


async def read(agent: Agent, clock: Clock, host_id: int = 7, step: float = 300.0, device_type: str = "cisco_xe"):
    clock.at += step
    return await qh.read_in_poll(host_id, device_type, agent.get, agent.walk_table, IF_DETAILS, now=clock.at)


def by_path(state_: dict) -> dict[tuple[str, str], dict]:
    return {(i["direction"], i["path"]): i for i in state_["items"]}


# ── The configuration join ───────────────────────────────────────────────────


async def test_flat_and_nested_policies_join_into_class_rows(_fresh):
    state_ = await read(device(quiet()), _fresh)
    rows = by_path(state_)
    assert list(rows) == [
        ("input", "WAN-IN/SCAVENGER"),
        ("input", "WAN-IN/class-default"),
        ("output", "WAN-SHAPE/class-default"),
        ("output", "WAN-SHAPE/class-default/WAN-CHILD/VOICE"),
        ("output", "WAN-SHAPE/class-default/WAN-CHILD/class-default"),
        ("output", "WAN-SHAPE/class-default/WAN-CHILD/BULK-DATA"),
    ]
    voice = rows[("output", "WAN-SHAPE/class-default/WAN-CHILD/VOICE")]
    assert (voice["policy"], voice["class"], voice["parent_policy"], voice["parent_class"]) == (
        "WAN-CHILD",
        "VOICE",
        "WAN-SHAPE",
        "class-default",
    )
    assert voice["parent"] == "WAN-SHAPE/class-default"
    assert voice["priority_queue"] is True and voice["policed"] is True
    assert voice["if_name"] == "GigabitEthernet0/0/1" and voice["if_type"] == "main interface"
    top = rows[("output", "WAN-SHAPE/class-default")]
    assert top["parent"] == "" and top["priority_queue"] is False and top["policed"] is False
    # The control plane policy is not read.
    assert not any(i["policy"] == "COPP" for i in state_["items"])
    assert state_["class_count"] == 6 and state_["truncated"] == 0
    # A first read has no rates.
    assert all(i["offered_bps"] is None for i in state_["items"])
    # Unknown for the watched classes; class-default (not watched) never drops past a threshold.
    assert {i["class"]: i["condition"] for i in state_["items"] if i["watched"]} == {
        "SCAVENGER": None,
        "VOICE": None,
        "BULK-DATA": None,
    }


async def test_rates_drop_percent_and_queue_depth(_fresh, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "qos_poll_interval_seconds", 60)
    agent = device(quiet(), queues={"100.401": (0, 0)}, police={"100.402": (0, 0, 0)})
    await read(agent, _fresh)
    later = quiet(2)
    # VOICE offered 1 MB in 100 s and dropped 10 kB of it.
    later["100.400"] = (2_000_000, 1_990_000, 10_000, 20)
    agent.rows.update(
        counter_rows(later, queues={"100.401": (1500, 20)}, police={"100.402": (1_000_000, 500_000, 1000)})
    )
    voice = by_path(await read(agent, _fresh, step=100.0))[("output", "WAN-SHAPE/class-default/WAN-CHILD/VOICE")]
    assert voice["offered_bps"] == pytest.approx(80_000.0)
    assert voice["post_bps"] == pytest.approx(79_200.0)
    assert voice["drop_bps"] == pytest.approx(800.0)
    assert voice["drop_pps"] == pytest.approx(0.2)
    assert voice["drop_pct"] == pytest.approx(1.0)
    assert voice["queue_depth_bytes"] == 1500 and voice["queue_discard_pps"] == pytest.approx(0.2)
    assert voice["police_exceeded_bps"] == pytest.approx(40_000.0)
    assert voice["police_violated_bps"] == pytest.approx(80.0)


def test_counter_reset_gives_no_rate():
    previous = qh._Previous("p/c", qh.Counters(pre=5_000, post=5_000, drop_bytes=10, drop_pkts=1), 0.0)
    reset = qh.class_rates(previous, qh.Counters(pre=100, post=100, drop_bytes=0, drop_pkts=0), "p/c", 300.0)
    assert all(value is None for value in reset.values())
    # A counter near the 32-bit limit that grows past it is a plain delta.
    near = qh._Previous("p/c", qh.Counters(pre=2**32 - 10, post=0, drop_bytes=0, drop_pkts=0), 0.0)
    grown = qh.class_rates(near, qh.Counters(pre=2**32 + 90, post=0, drop_bytes=0, drop_pkts=0), "p/c", 100.0)
    assert grown["offered_bps"] == pytest.approx(8.0)
    # Another class under the same instance (re-indexed): no rate.
    assert qh.class_rates(previous, previous.counters, "p/other", 300.0)["offered_bps"] is None


# ── Alert logic ──────────────────────────────────────────────────────────────


def _item(cls: str, drop_bps: float | None, drop_pct: float | None, *, priority_queue=False) -> dict:
    return {
        "if_index": WAN,
        "if_name": "GigabitEthernet0/0/1",
        "if_type": "main interface",
        "policy_index": "100",
        "direction": "output",
        "policy": "WAN-CHILD",
        "class": cls,
        "parent": "",
        "path": f"WAN-CHILD/{cls}",
        "priority_queue": priority_queue,
        "drop_bps": drop_bps,
        "drop_pct": drop_pct,
        "offered_bps": 100_000.0,
    }


def test_thresholds_and_consecutive_reads():
    conf = qh.Settings(drop_pct=1.0, min_bps=8000, consecutive=2, priority_patterns=qh.parse_patterns("*voice*"))

    def run(items):
        qh.evaluate(1, items, conf)
        return {i["class"]: (i["condition"], i["streak"], i["alerting"]) for i in items}

    first = [
        _item("VOICE", 100.0, 0.1),  # a priority class by name: any drop
        _item("REALTIME", 50.0, 0.05, priority_queue=True),  # by its priority queue
        _item("BULK-DATA", 20_000.0, 20.0),
        _item("BEST-EFFORT", 2_000.0, 30.0),  # over the % but under the bits
        _item("class-default", 90_000.0, 90.0),  # normal congestion drops
    ]
    assert run(first) == {
        "VOICE": (True, 1, False),
        "REALTIME": (True, 1, False),
        "BULK-DATA": (True, 1, False),
        "BEST-EFFORT": (False, 0, False),
        "class-default": (False, 0, False),
    }
    second = run([_item("VOICE", 100.0, 0.1), _item("BULK-DATA", None, None), _item("class-default", 1e6, 99.0)])
    # BULK-DATA's read had no rate: its streak holds, nothing raised or cleared.
    assert second == {"VOICE": (True, 2, True), "BULK-DATA": (None, 1, False), "class-default": (False, 0, False)}
    assert run([_item("VOICE", 0.0, 0.0)])["VOICE"] == (False, 0, False)
    # class-default alerts only when the setting says so.
    loud = qh.Settings(consecutive=1, alert_class_default=True)
    items = [_item("class-default", 90_000.0, 90.0)]
    qh.evaluate(2, items, loud)
    assert items[0]["alerting"] is True and items[0]["priority"] is False


def test_priority_patterns():
    patterns = qh.parse_patterns(" *Voice* , ef ,, EF-* ,*voice*")
    assert patterns == ("*voice*", "ef", "ef-*")
    assert qh.priority_by_name("VOICE-BEARER", patterns)
    assert qh.priority_by_name("EF", patterns) and qh.priority_by_name("ef-video", patterns)
    assert not qh.priority_by_name("class-default", ("*",))
    assert not qh.priority_by_name("BEST-EFFORT", patterns)
    defaults = qh.parse_patterns(state.MONITORING_DEFAULTS["qos_priority_classes"])
    assert qh.priority_by_name("VIDEO-CONF", defaults) and not qh.priority_by_name("class-default", defaults)


async def test_alerts_raise_and_clear_through_the_poll(_fresh):
    group_id, host_id = await add_host("cisco_xe", "192.0.2.161")
    agent = device(quiet())
    await read(agent, _fresh, host_id)
    dropping = quiet(2)
    dropping["100.400"] = (2_000_000, 1_999_000, 1_000, 2)  # VOICE: a little
    dropping["100.500"] = (2_000_000, 1_000_000, 1_000_000, 900)  # child class-default: a lot
    dropping["100.600"] = (2_000_000, 1_500_000, 500_000, 400)  # BULK-DATA: 50%
    voice_key = f"{host_id}:{qh.ALERT_METRIC}:GigabitEthernet0/0/1:output:WAN-SHAPE/class-default/WAN-CHILD/VOICE"
    bulk_key = f"{host_id}:{qh.ALERT_METRIC}:GigabitEthernet0/0/1:output:WAN-SHAPE/class-default/WAN-CHILD/BULK-DATA"
    for step in (1, 2):
        counters = {k: (v[0] * step, v[1] * step, v[2] * step, v[3] * step) for k, v in dropping.items()}
        agent.rows.update(counter_rows(counters))
        result = res(host_id, **{qh.RESULT_KEY: await read(agent, _fresh, host_id)})
        await evaluate(host_id, group_id, result)
        if step == 1:
            assert not {voice_key, bulk_key} & set(await open_alerts(host_id))
    alerts = await open_alerts(host_id)
    assert voice_key in alerts and bulk_key in alerts
    assert alerts[voice_key]["severity"] == "critical" and alerts[bulk_key]["severity"] == "warning"
    assert alerts[voice_key]["metric"] == qh.ALERT_METRIC
    assert "Priority QoS class VOICE" in alerts[voice_key]["message"]
    assert not any(k.endswith("/class-default") for k in alerts if qh.ALERT_METRIC in k)
    assert qh.metric_value(result, qh.DROP_PCT_MAX_METRIC) == pytest.approx(25.0)
    assert qh.metric_value(result, qh.PRIORITY_DROP_METRIC) == pytest.approx(80.0 / 3, rel=0.01)

    # A poll that is not a QoS read changes nothing.
    await evaluate(host_id, group_id, res(host_id))
    assert voice_key in await open_alerts(host_id)
    # A read with no drop clears them.
    agent.rows.update(counter_rows({k: (v[0] * 4, v[1] * 4, v[2] * 2, v[3] * 2) for k, v in dropping.items()}))
    await evaluate(host_id, group_id, res(host_id, **{qh.RESULT_KEY: await read(agent, _fresh, host_id)}))
    assert not {voice_key, bulk_key} & set(await open_alerts(host_id))


async def test_disabled_read_clears_alerts(_fresh, monkeypatch):
    group_id, host_id = await add_host("cisco_ios", "192.0.2.162")
    key = f"{host_id}:{qh.ALERT_METRIC}:Gi0/1:output:P/VOICE"
    await db.create_monitoring_alert(
        host_id=host_id,
        poll_id=await db.create_monitoring_poll(host_id),
        alert_type=qh.ALERT_TYPE,
        metric=qh.ALERT_METRIC,
        message="x",
        severity="critical",
        value=1.0,
        dedup_key=key,
    )
    monkeypatch.setitem(state.MONITORING_CONFIG, "qos_monitoring_enabled", False)
    off = await read(device(quiet()), _fresh, host_id)
    assert off["disabled"] and off["items"] == []
    await evaluate(host_id, group_id, res(host_id, **{qh.RESULT_KEY: off}))
    assert key not in await open_alerts(host_id)


# ── Cost: cadence, config cache, cap, empty tables ───────────────────────────


async def test_cadence_and_platforms(_fresh):
    agent = device(quiet())
    assert await read(agent, _fresh, step=0) is not None
    # Not due again before about the interval.
    assert await read(agent, _fresh, step=100.0) is None
    assert await read(agent, _fresh, step=200.0) is not None
    assert await read(agent, _fresh, host_id=8, device_type="juniper_junos") is None
    assert await read(agent, _fresh, host_id=9, device_type="cisco_nxos") is None


async def test_config_cached_and_refreshed(_fresh):
    agent = device(quiet())
    await read(agent, _fresh)
    config_walks = set(qh.CONFIG_COLUMNS)
    assert config_walks <= set(agent.walks)
    agent.walks.clear()
    await read(agent, _fresh)
    # Only the service policy column and the counters are walked.
    assert not config_walks & set(agent.walks)
    assert qh.SP_IF_INDEX in agent.walks and qh.CM_DROP_BYTE64 in agent.walks
    # No class polices or queues on the input policy alone; with both here
    # every counter column is read.
    assert set(qh.QUEUE_COLUMNS) <= set(agent.walks) and set(qh.POLICE_COLUMNS) <= set(agent.walks)

    # A class added to an attached policy: its counters show it, the next
    # read reads the configuration again and has it.
    objects = [*OBJECTS, (110, 113, 2006, qh.OBJ_CLASSMAP, 110)]
    agent.rows.update(config_rows(objects))
    agent.rows[f"{qh.CLASS_MAP_NAME}.2006"] = "NEW-CLASS"
    agent.rows.update(counter_rows({"110.113": (5, 5, 0, 0)}))
    agent.walks.clear()
    state_ = await read(agent, _fresh)
    assert not config_walks & set(agent.walks) and "NEW-CLASS" not in {i["class"] for i in state_["items"]}
    agent.walks.clear()
    state_ = await read(agent, _fresh)
    assert config_walks <= set(agent.walks) and "NEW-CLASS" in {i["class"] for i in state_["items"]}

    # A service policy removed from an interface: read again at once.
    del agent.rows[f"{qh.SP_IF_INDEX}.110"]
    agent.walks.clear()
    state_ = await read(agent, _fresh)
    assert config_walks <= set(agent.walks)
    assert {i["direction"] for i in state_["items"]} == {"output"}

    # And after the hour, whatever happened.
    agent.walks.clear()
    await read(agent, _fresh, step=qh.CONFIG_TTL_SECONDS)
    assert config_walks <= set(agent.walks)


async def test_truncation_cap_reads_the_first_classes_by_get(_fresh, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "qos_max_classes", 2)
    agent = device(quiet())
    state_ = await read(agent, _fresh)
    assert state_["class_count"] == 6 and state_["truncated"] == 4
    assert [i["path"] for i in state_["items"]] == ["WAN-IN/SCAVENGER", "WAN-IN/class-default"]
    # Counters by GET of just those two classes; no counter column walked.
    assert not set(qh.CM_COLUMNS) & set(agent.walks)
    assert agent.asked() == {f"{column}.{i}" for column in qh.CM_COLUMNS for i in ("110.111", "110.112")}
    snap = qh.snapshot(state_)
    assert snap["truncated"] == 4 and len(snap["classes"]) == 2


async def test_no_service_policy_is_confirmed_then_skipped(_fresh):
    agent = Agent({})
    for _ in range(health_checks.EMPTY_CONFIRM_POLLS - 1):
        assert await read(agent, _fresh) is None
    confirmed = await read(agent, _fresh)
    assert sh.is_empty(confirmed) and not confirmed.get("disabled")
    agent.walks.clear()
    # Within the hour: not walked, still read empty.
    assert sh.is_empty(await read(agent, _fresh))
    assert agent.walks == []


async def test_walk_cut_short_reads_nothing(_fresh):
    agent = device(quiet())
    agent.cut = {qh.OBJ_TYPE}
    assert await read(agent, _fresh) is None


# ── Samples, storage ─────────────────────────────────────────────────────────


async def test_samples_and_snapshot(_fresh):
    agent = device(quiet())
    await read(agent, _fresh)
    agent.rows.update(counter_rows(quiet(2)))
    state_ = await read(agent, _fresh)
    rows = qh.metric_sample_rows({"host_id": 7, qh.RESULT_KEY: state_})
    voice = [r for r in rows if json.loads(r[2]).get("class") == "VOICE"]
    assert {r[1] for r in voice} == {
        "qos_class_offered_bps",
        "qos_class_post_bps",
        "qos_class_drop_bps",
        "qos_class_drop_pct",
    }
    assert json.loads(voice[0][2]) == {
        "class": "VOICE",
        "direction": "output",
        "if_name": "GigabitEthernet0/0/1",
        "parent": "WAN-SHAPE/class-default",
        "policy": "WAN-CHILD",
    }
    assert (7, qh.DROP_PCT_MAX_METRIC, "{}", 0.0) in rows
    # Not a QoS read: no sample.
    assert qh.metric_sample_rows({"host_id": 7}) == []
    assert qh.metric_value({"host_id": 7}, qh.DROP_PCT_MAX_METRIC) is None


# ── API ──────────────────────────────────────────────────────────────────────


def test_qos_endpoints_and_scope(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group = int(admin.post("/api/inventory", json={"name": "qos-east"}).json()["id"])
    other_group = int(admin.post("/api/inventory", json={"name": "qos-west"}).json()["id"])
    host = admin.post(
        f"/api/inventory/{group}/hosts",
        json={"hostname": "edge-q1", "ip_address": "192.0.2.163", "device_type": "cisco_xe"},
    )
    host_id = int(host.json()["id"])
    other = admin.post(
        f"/api/inventory/{other_group}/hosts",
        json={"hostname": "edge-q2", "ip_address": "192.0.2.164", "device_type": "cisco_ios"},
    )
    other_id = int(other.json()["id"])
    path = f"/api/monitoring/hosts/{host_id}/qos"

    empty = admin.get(path)
    assert empty.status_code == 200, empty.text
    assert empty.json()["applies"] is True and empty.json()["classes"] == []

    item = _item("VOICE", 800.0, 1.0, priority_queue=True)
    labels = qh.labels_json(item)
    snap = {"read_at": "2026-11-30 10:00:00", "class_count": 3, "truncated": 1, "classes": [{**item, "labels": labels}]}

    async def _store():
        await db.upsert_qos_snapshot(host_id, snap)
        await db.upsert_qos_snapshot(other_id, {**snap, "classes": [{**item, "drop_bps": 9000.0}]})
        await db.create_metric_samples_batch(
            [(host_id, "qos_class_drop_bps", labels, 800.0), (host_id, "qos_class_offered_bps", labels, 80_000.0)]
        )

    asyncio.run(_store())
    body = admin.get(path).json()
    assert (body["class_count"], body["truncated"], body["classes"][0]["class"]) == (3, 1, "VOICE")
    assert body["read_at"]

    history = admin.get(
        f"{path}/history",
        params={
            "if_name": "GigabitEthernet0/0/1",
            "direction": "output",
            "policy": "WAN-CHILD",
            "class": "VOICE",
            "parent": "",
            "range": "6h",
        },
    )
    assert history.status_code == 200, history.text
    assert history.json()["source"] == "raw"
    assert history.json()["labels"] == labels
    assert [p[1] for p in history.json()["series"]["qos_class_drop_bps"]] == [800.0]
    assert (
        admin.get(
            f"{path}/history", params={"if_name": "x", "direction": "up", "policy": "p", "class": "c"}
        ).status_code
        == 400
    )
    # No class named: nothing to show.
    unnamed = admin.get(f"{path}/history")
    assert unnamed.status_code == 200 and not any(unnamed.json()["series"].values())
    bad_range = admin.get(
        f"{path}/history", params={"if_name": "x", "direction": "input", "policy": "p", "class": "c", "range": "2y"}
    )
    assert bad_range.status_code == 400

    top = admin.get("/api/monitoring/qos/top-drops").json()["classes"]
    assert [(r["host_id"], r["drop_bps"]) for r in top] == [(other_id, 9000.0), (host_id, 800.0)]
    assert (
        admin.get("/api/monitoring/qos/top-drops", params={"group_id": group}).json()["classes"][0]["host_id"]
        == host_id
    )
    assert admin.get("/api/monitoring/hosts/999999/qos").status_code == 404

    # A reader of the first group only.
    reader = user_client(admin, "qos-reader", features=["monitoring"], read_groups=[group])
    assert reader.get(path).status_code == 200
    assert reader.get(f"/api/monitoring/hosts/{other_id}/qos").status_code == 404
    assert [r["host_id"] for r in reader.get("/api/monitoring/qos/top-drops").json()["classes"]] == [host_id]
    # Without the monitoring feature.
    plain = user_client(admin, "qos-plain", features=["inventory"])
    assert plain.get(path).status_code == 403
