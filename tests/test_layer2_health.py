"""Layer 2 health in the monitoring poll (netcontrol/layer2_health.py):
spanning tree root changes and topology change storms (BRIDGE-MIB, Cisco
PVST+ per VLAN), LACP port-channel members (IEEE8023-LAG-MIB).

Invented rows shaped as each MIB defines them (BridgeId and MacAddress
octets, LacpState bits); the MACs are in the documentation range
00:00:5e:00:53:xx. The wiring tests run the poll and the alert evaluation
against the test database. No device, SDK or network.
"""

from __future__ import annotations

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import health_checks as hc, interface_rules as ir, layer2_health as l2, snmp_health as sh

from snmp_health_fakes import SYS_UPTIME, Agent, add_host, evaluate, open_alerts, poll, res

ATTACHED = l2.AGG_PORT_ATTACHED
ACTOR = l2.AGG_PORT_ACTOR_OPER_STATE
PARTNER = l2.AGG_PORT_PARTNER_OPER_STATE
ROOT = l2.STP_DESIGNATED_ROOT
IF_NAME, IF_ADMIN, IF_OPER = sh.IF_NAME, sh.IF_ADMIN_STATUS, sh.IF_OPER_STATUS

# LacpState: activity, aggregation, synchronization, collecting,
# distributing (bits 0, 2, 3, 4, 5; bit 0 the high bit).
BUNDLED = bytes([0xBC])
# activity and aggregation only: not in sync.
OUT_OF_SYNC = bytes([0xA0])

PO1 = "5001"
NAMES = {
    f"{IF_NAME}.{PO1}": "Po1",
    f"{IF_NAME}.10101": "Gi1/0/1",
    f"{IF_NAME}.10102": "Gi1/0/2",
    f"{IF_NAME}.10103": "Gi1/0/3",
}


def bridge(priority: int, last: int) -> bytes:
    return priority.to_bytes(2, "big") + bytes([0x00, 0x00, 0x5E, 0x00, 0x53, last])


def mac(last: int) -> str:
    return f"00:00:5e:00:53:{last:02x}"


def lag_rows(members: dict[str, tuple[int, bytes]]) -> dict:
    rows: dict = {}
    for port, (agg, actor) in members.items():
        rows[f"{ATTACHED}.{port}"] = agg
        rows[f"{ACTOR}.{port}"] = actor
        rows[f"{PARTNER}.{port}"] = BUNDLED
    return rows


def _items(table: dict, check: sh.HealthCheck) -> dict[str, dict]:
    return {i["index"]: i for i in sh.select(check, table)["items"]}


async def _lacp(agent: Agent, host_id: int = 1) -> dict:
    return await l2.LACP.read(agent.get, agent.walk, host_id)


# ── LACP members ─────────────────────────────────────────────────────────────


async def test_a_member_that_left_its_bundle_alerts_and_the_last_one_is_critical():
    agent = Agent(lag_rows({"10101": (5001, BUNDLED), "10102": (5001, BUNDLED)}))
    table = await _lacp(agent)
    assert _items(table, l2.LACP_MEMBER) == {}
    assert table[l2.AGGREGATES_KEY] == [{"if_index": 5001, "active": 2, "members": 2}]
    assert agent.gets == []
    # Gi1/0/2 goes down: no longer attached, not in sync.
    agent.rows.update(lag_rows({"10102": (0, OUT_OF_SYNC)}))
    agent.answers = {**NAMES, f"{IF_ADMIN}.10102": 1, f"{IF_OPER}.10102": 2}
    table = await _lacp(agent)
    members = sh.select(l2.LACP_MEMBER, table)
    checks = sh.alert_checks(l2.LACP_MEMBER, 1, members)
    assert [(c["message"], c["severity"], c["dedup_key"]) for c in checks] == [
        (
            "Po1 member Gi1/0/2 is out of the bundle (link down): 1 of 2 members active",
            "warning",
            "1:lacp_member_down:10102",
        )
    ]
    bundles = sh.alert_checks(l2.LACP_BUNDLE, 1, sh.select(l2.LACP_BUNDLE, table))
    assert [(c["message"], c["severity"], c["dedup_key"]) for c in bundles] == [
        (
            "Po1 is down to its last member: 1 of 2 members active (lost Gi1/0/2)",
            "critical",
            "1:lacp_bundle_degraded:5001",
        )
    ]
    assert table[l2.AGGREGATES_KEY] == [{"if_index": 5001, "active": 1, "members": 2}]


async def test_one_member_of_three_lost_is_a_warning_only_and_clears_when_back():
    agent = Agent(lag_rows({p: (5001, BUNDLED) for p in ("10101", "10102", "10103")}), NAMES)
    await _lacp(agent)
    agent.rows.update(lag_rows({"10103": (5001, OUT_OF_SYNC)}))
    table = await _lacp(agent)
    member = _items(table, l2.LACP_MEMBER)["10103"]
    assert (member["class"], member["status"]) == (sh.DOWN, "out of the bundle (not in sync): 2 of 3 members active")
    assert _items(table, l2.LACP_BUNDLE)[PO1]["class"] == sh.OK
    agent.rows.update(lag_rows({"10103": (5001, BUNDLED)}))
    table = await _lacp(agent)
    members = sh.select(l2.LACP_MEMBER, table)
    open_keys = ["1:lacp_member_down:10103"]
    assert sh.cleared_keys(l2.LACP_MEMBER, 1, members, open_keys) == open_keys


async def test_the_whole_aggregate_down_is_critical():
    agent = Agent(lag_rows({"10101": (5001, BUNDLED), "10102": (5001, BUNDLED)}), NAMES)
    await _lacp(agent)
    agent.rows.update(lag_rows({"10101": (0, OUT_OF_SYNC), "10102": (0, OUT_OF_SYNC)}))
    table = await _lacp(agent)
    bundle = _items(table, l2.LACP_BUNDLE)[PO1]
    assert bundle["status"] == "without an active member: 0 of 2 members active (lost Gi1/0/1, Gi1/0/2)"
    assert len(sh.alert_checks(l2.LACP_MEMBER, 1, sh.select(l2.LACP_MEMBER, table))) == 2


async def test_an_admin_down_member_is_shown_not_alerted():
    agent = Agent(lag_rows({"10101": (5001, BUNDLED), "10102": (5001, BUNDLED)}))
    await _lacp(agent)
    agent.rows.update(lag_rows({"10102": (0, OUT_OF_SYNC)}))
    agent.answers = {**NAMES, f"{IF_ADMIN}.10102": 2, f"{IF_OPER}.10102": 2}
    table = await _lacp(agent)
    member = _items(table, l2.LACP_MEMBER)["10102"]
    assert (member["class"], member["status"]) == (sh.ADMIN_DOWN, "shut down by an operator (1 of 2 members active)")
    assert sh.alert_checks(l2.LACP_MEMBER, 1, sh.select(l2.LACP_MEMBER, table)) == []
    # An operator's shutdown does not make the port-channel degraded.
    assert sh.alert_checks(l2.LACP_BUNDLE, 1, sh.select(l2.LACP_BUNDLE, table)) == []


async def test_a_member_never_bundled_raises_nothing_and_a_removed_one_is_forgotten():
    agent = Agent(lag_rows({"10101": (5001, BUNDLED), "10102": (5001, BUNDLED), "10103": (5001, OUT_OF_SYNC)}))
    table = await _lacp(agent)
    assert table[l2.AGGREGATES_KEY] == [{"if_index": 5001, "active": 2, "members": 2}]
    assert _items(table, l2.LACP_MEMBER) == {}
    # Gi1/0/2 taken out of the channel: gone from the table, forgotten.
    for column in (ATTACHED, ACTOR, PARTNER):
        del agent.rows[f"{column}.10102"]
    table = await _lacp(agent)
    assert _items(table, l2.LACP_MEMBER) == {}
    assert table[l2.AGGREGATES_KEY] == [{"if_index": 5001, "active": 1, "members": 1}]


async def test_a_device_without_the_lag_mib_reads_empty_and_a_cut_walk_reads_nothing():
    assert sh.is_empty(await _lacp(Agent({})))
    assert await _lacp(Agent(lag_rows({"10101": (5001, BUNDLED)}), cut={ACTOR})) is None


async def test_turned_off_the_reads_walk_nothing_and_clear(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "lacp_health_enabled", False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "stp_health_enabled", False)
    agent = Agent(lag_rows({"10101": (5001, BUNDLED)}))
    table = await _lacp(agent)
    stp = await l2.STP.read(agent.get, agent.walk, 1)
    assert agent.walks == []
    open_keys = ["1:lacp_member_down:10101"]
    assert sh.cleared_keys(l2.LACP_MEMBER, 1, sh.select(l2.LACP_MEMBER, table), open_keys) == open_keys
    assert sh.select(l2.STP_STORM, stp)["items"] == []


def test_member_counts_on_the_interface_rows_and_the_rule_metric():
    rows = [{"if_index": 5001, "name": "Po1", "status": "up"}, {"if_index": 10101, "name": "Gi1/0/1", "status": "up"}]
    l2.annotate_interfaces(rows, [{"if_index": 5001, "active": 1, "members": 2}])
    assert rows[0]["lacp_active_members"] == 1 and rows[0]["lacp_members"] == 2
    assert "lacp_members" not in rows[1]
    assert ir.interface_reading(ir.LACP_ACTIVE_METRIC, rows[0], None) == 1.0
    assert ir.interface_reading(ir.LACP_ACTIVE_METRIC, rows[1], None) is None
    assert ir.interface_reading(ir.LACP_ACTIVE_METRIC, {**rows[0], "status": "down"}, None) == 1.0
    assert ir.interface_reading(ir.LACP_ACTIVE_METRIC, {**rows[0], "status": "admin_down"}, None) is ir.GONE
    assert ir.is_interface_metric("lacp_active_members")


# ── Spanning tree ────────────────────────────────────────────────────────────


def stp_rows(root: bytes) -> dict:
    return {f"{ROOT}.0": root}


def stp_answers(root_port: int, changes: int, own: int = 0x10) -> dict:
    return {
        l2.STP_ROOT_PORT: root_port,
        l2.STP_TOP_CHANGES: changes,
        l2.STP_TIME_SINCE_CHANGE: 12000,
        l2.BASE_BRIDGE_ADDRESS: bytes([0x00, 0x00, 0x5E, 0x00, 0x53, own]),
    }


async def test_a_root_change_names_old_and_new_root():
    agent = Agent(stp_rows(bridge(32769, 0x01)), stp_answers(1, 40))
    table = await l2.STP.read(agent.get, agent.walk, 1)
    assert l2.ROOT_CHANGES_KEY not in table
    agent.rows = stp_rows(bridge(24577, 0x02))
    table = await l2.STP.read(agent.get, agent.walk, 1)
    [change] = table[l2.ROOT_CHANGES_KEY]
    assert (change["from"], change["to"]) == (f"{mac(1)} priority 32769", f"{mac(2)} priority 24577")
    assert not change["became_root"] and not change["lost_root"]
    check = l2.root_change_check(1, table[l2.ROOT_CHANGES_KEY])
    assert check["dedup_key"] == "1:stp_root_change:event" and check["alert_type"] == "event"
    assert check["message"] == (
        f"Spanning tree root changed: the spanning tree root {mac(1)} priority 32769 -> {mac(2)} priority 24577"
    )
    # The same root again: no change.
    assert l2.ROOT_CHANGES_KEY not in await l2.STP.read(agent.get, agent.walk, 1)


async def test_this_switch_becoming_root_and_the_root_named_from_inventory():
    group_id, host_id = await add_host("arista_eos")
    other = await db.add_host(group_id, "core-switch-b", "192.0.2.91", "arista_eos")
    l2._BRIDGES[other] = mac(0x02)
    agent = Agent(stp_rows(bridge(32769, 0x02)), stp_answers(3, 40, own=0x10))
    await l2.STP.read(agent.get, agent.walk, host_id)
    # The root went away; this switch (bridge 00:00:5e:00:53:10) is now root.
    agent.rows = stp_rows(bridge(32769, 0x10))
    agent.answers.update({l2.STP_ROOT_PORT: 0})
    table = await l2.STP.read(agent.get, agent.walk, host_id)
    [change] = table[l2.ROOT_CHANGES_KEY]
    assert change["from"] == f"{mac(2)} priority 32769 (core-switch-b)"
    assert change["to"] == f"{mac(0x10)} priority 32769 (device-a)"
    assert change["became_root"]
    assert l2.root_changes_message([change]).endswith(", this switch is now the root")
    events = await db.get_stp_topology_events(unacknowledged_only=False, limit=10)
    assert [(e["event_type"], e["host_id"], e["vlan_id"]) for e in events] == [("root_changed", host_id, 0)]


async def test_a_root_port_change_under_the_same_root_is_reported():
    agent = Agent(stp_rows(bridge(32769, 0x01)), stp_answers(1, 40))
    await l2.STP.read(agent.get, agent.walk, 1)
    agent.answers.update(
        {
            l2.STP_ROOT_PORT: 2,
            f"{l2.BASE_PORT_IF_INDEX}.1": 10101,
            f"{l2.BASE_PORT_IF_INDEX}.2": 10102,
            **NAMES,
        }
    )
    table = await l2.STP.read(agent.get, agent.walk, 1)
    [change] = table[l2.ROOT_CHANGES_KEY]
    assert change["root_port"] == {"from": "Gi1/0/1", "to": "Gi1/0/2"}
    assert l2.root_changes_message([change]) == (
        "Spanning tree root changed: the spanning tree root port Gi1/0/1 -> Gi1/0/2"
    )


class _VlanAgents:
    """A Cisco switch's per-VLAN BRIDGE-MIB: one agent per VLAN context."""

    def __init__(self, default: Agent, vlans: dict[int, Agent]):
        self.default = default
        self.vlans = vlans
        self.asked: list[int] = []

    def get(self) -> l2.VlanGet:
        def in_vlan(vlan: int):
            self.asked.append(vlan)
            return self.vlans[vlan].get

        return l2.VlanGet(self.default.get, in_vlan)


def vlan_answers(root: bytes, root_port: int, changes: int) -> dict:
    return {
        f"{ROOT}.0": root,
        **{k: v for k, v in stp_answers(root_port, changes).items() if k != l2.BASE_BRIDGE_ADDRESS},
    }


async def test_pvst_reads_each_operational_vlan_in_its_context(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "stp_max_vlans", 16)
    vtp = l2.VTP_VLAN_STATE
    default = Agent(
        {
            **stp_rows(bridge(32769, 0x01)),
            f"{vtp}.1.1": 1,
            f"{vtp}.1.10": 1,
            f"{vtp}.1.20": 1,
            f"{vtp}.1.30": 2,  # suspended
            f"{vtp}.1.1002": 1,  # reserved
        },
        stp_answers(1, 40),
    )
    vlan10 = Agent({}, vlan_answers(bridge(32778, 0x01), 1, 7))
    vlan20 = Agent({}, vlan_answers(bridge(32788, 0x03), 2, 9))
    agents = _VlanAgents(default, {10: vlan10, 20: vlan20})
    table = await l2.STP_PER_VLAN.read(agents.get(), default.walk, 1)
    assert agents.asked == [10, 20]
    assert [i["name"] for i in sh.select(l2.STP_STORM, table)["items"]] == [
        "VLAN 1 spanning tree",
        "VLAN 10 spanning tree",
        "VLAN 20 spanning tree",
    ]
    # VLAN 20's root moves to 00:00:5e:00:53:04; VLAN 10 stays.
    vlan20.answers[f"{ROOT}.0"] = bridge(32788, 0x04)
    table = await l2.STP_PER_VLAN.read(agents.get(), default.walk, 1)
    assert [c["instance"] for c in table[l2.ROOT_CHANGES_KEY]] == ["20"]
    assert l2.root_changes_message(table[l2.ROOT_CHANGES_KEY]).startswith(
        f"Spanning tree root changed: VLAN 20 root {mac(3)} priority 32788 -> {mac(4)}"
    )


async def test_the_vlan_cap_is_honoured(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "stp_max_vlans", 1)
    vtp = l2.VTP_VLAN_STATE
    default = Agent({**stp_rows(bridge(32769, 0x01)), f"{vtp}.1.10": 1, f"{vtp}.1.20": 1}, stp_answers(1, 40))
    agents = _VlanAgents(default, {10: Agent({}, vlan_answers(bridge(32778, 1), 1, 0))})
    await l2.STP_PER_VLAN.read(agents.get(), default.walk, 1)
    assert agents.asked == [10]


async def test_a_topology_change_storm_takes_two_polls_and_clears():
    agent = Agent(stp_rows(bridge(32769, 0x01)), stp_answers(1, 100))

    async def read(changes: int) -> dict:
        agent.answers[l2.STP_TOP_CHANGES] = changes
        return await l2.STP.read(agent.get, agent.walk, 1)

    first = _items(await read(100), l2.STP_STORM)["0"]
    assert first["class"] == sh.TRANSITIONAL
    assert l2.metric_value({"stp_storm_health": sh.select(l2.STP_STORM, await read(100))}, "stp_topology_changes") == 0
    assert _items(await read(110), l2.STP_STORM)["0"]["class"] == sh.TRANSITIONAL
    table = await read(118)
    storm = sh.select(l2.STP_STORM, table)
    [check] = sh.alert_checks(l2.STP_STORM, 1, storm)
    assert check["message"] == (
        "Spanning tree is in a topology change storm: 8 changes since the last poll, 5 or more at 2 polls in a row"
    )
    assert check["dedup_key"] == "1:stp_topology_storm:0"
    assert l2.metric_value({"stp_storm_health": storm}, "stp_topology_changes") == 8.0
    calm = sh.select(l2.STP_STORM, await read(119))
    assert sh.cleared_keys(l2.STP_STORM, 1, calm, [check["dedup_key"]]) == [check["dedup_key"]]
    # A counter that went back (a reload) starts over.
    assert _items(await read(3), l2.STP_STORM)["0"]["class"] == sh.TRANSITIONAL


async def test_a_switch_without_spanning_tree_reads_empty():
    assert sh.is_empty(await l2.STP.read(Agent({}).get, Agent({}).walk, 1))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (bridge(32769, 1), (mac(1), f"{mac(1)} priority 32769")),
        ("0x" + bridge(4097, 2).hex(), (mac(2), f"{mac(2)} priority 4097")),
        (bytes(8), None),
        ("No Such Object currently exists at this OID", None),
        (b"\x80\x01", None),
    ],
)
def test_bridge_ids(raw, expected):
    assert l2.bridge_id(raw) == expected


# ── The poll, the alerts, the memory ─────────────────────────────────────────


async def test_the_poll_raises_and_a_member_lost_across_a_restart_still_alerts(monkeypatch):
    group_id, host_id = await add_host("cisco_ios")
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    rows = {
        f"{SYS_UPTIME}.0": 4200,
        f"{IF_OPER}.{PO1}": 1,
        f"{IF_OPER}.10101": 1,
        f"{IF_OPER}.10102": 1,
        **lag_rows({"10101": (5001, BUNDLED), "10102": (5001, BUNDLED)}),
    }
    agent = Agent(rows, NAMES)
    result = await poll(monkeypatch, host, agent)
    po1 = next(i for i in result["if_details"] if i["if_index"] == 5001)
    assert (po1["lacp_active_members"], po1["lacp_members"]) == (2, 2)
    await evaluate(host_id, group_id, result)
    stored = {(r["scope"], r["item_key"]) for r in await db.load_health_memory() if r["host_id"] == host_id}
    assert stored == {("layer2:lacp_member", "10101"), ("layer2:lacp_member", "10102")}
    hc.forget_all()  # a restart: only the saved memory knows the members
    agent.rows.update({f"{IF_OPER}.10102": 2, **lag_rows({"10102": (0, OUT_OF_SYNC)})})
    agent.answers = {**NAMES, f"{IF_ADMIN}.10102": 1, f"{IF_OPER}.10102": 2}
    result = await poll(monkeypatch, host, agent)
    await evaluate(host_id, group_id, result)
    alerts = await open_alerts(host_id)
    assert {f"{host_id}:lacp_member_down:10102", f"{host_id}:lacp_bundle_degraded:5001"} <= set(alerts)
    assert alerts[f"{host_id}:lacp_bundle_degraded:5001"]["severity"] == "critical"


async def test_a_root_change_across_a_restart_raises_the_event_alert(monkeypatch):
    group_id, host_id = await add_host("juniper_junos")
    host = {**(await db.get_host(host_id)), "group_id": group_id}
    agent = Agent({f"{SYS_UPTIME}.0": 4200, **stp_rows(bridge(32769, 0x01))}, stp_answers(1, 10))
    await evaluate(host_id, group_id, await poll(monkeypatch, host, agent))
    hc.forget_all()
    agent.rows.update(stp_rows(bridge(32769, 0x05)))
    result = await poll(monkeypatch, host, agent)
    assert [c["instance"] for c in result[l2.ROOT_CHANGES_KEY]] == ["0"]
    await evaluate(host_id, group_id, result)
    alert = (await open_alerts(host_id))[f"{host_id}:stp_root_change:event"]
    assert alert["metric"] == "stp_root_change" and alert["severity"] == "warning"
    # A rule on the changes per poll reads the storm state.
    assert hc.metric_value(res(host_id), "stp_topology_storm") is None


def test_the_checks_and_settings_are_wired():
    assert {"stp_topology_storm", "lacp_member_down", "lacp_bundle_degraded"} <= set(hc.METRICS)
    plan = hc.plan_for_device("cisco_ios")
    assert any(l2.STP_PER_VLAN in c.sources for c in plan) and any(l2.LACP in c.sources for c in plan)
    assert not any(l2.STP in c.sources for c in hc.plan_for_device("paloalto"))
    cfg = state._sanitize_monitoring_config({"stp_max_vlans": 900, "lacp_health_enabled": 0})
    assert cfg["stp_max_vlans"] == 256 and cfg["lacp_health_enabled"] is False and cfg["stp_health_enabled"] is True
