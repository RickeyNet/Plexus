"""The interface down alert scope "Links between network devices"
(netcontrol/port_links.py, netcontrol/neighbor_kind.py): an unplugged end
device is no problem, a lost uplink is, on a Catalyst and on a Meraki switch.

Invented host names and documentation addresses only.
"""

from __future__ import annotations

import importlib
import json
import sqlite3
import time

import netcontrol.app as app_module
import netcontrol.routes.meraki_alerts as meraki_routes
import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import netcontrol.routes.topology as topology
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import layer2_health, neighbor_kind, port_links, trap_rules
from netcontrol.integrations.meraki import alerts, alerts_sample, switch_diagnostics
from netcontrol.integrations.meraki.normalize import build_snapshot
from netcontrol.integrations.meraki.sample import build_sample_raw
from tools import migrate_sqlite_to_postgres as sqlite_tool

from mcp_helpers import admin_client
from query_counter import statements_counted
from snmp_health_fakes import add_host, evaluate, open_alerts
from test_interface_rules import _flag, _host_via_api, _if, _result

PC, UPLINK, SILENT, TRUNK = "Gi1/0/5", "Te1/1/1", "Gi1/0/9", "Gi1/0/24"
SERIAL = alerts_sample.SWITCH_SERIAL
SCOPE = "interface_down_alert_scope"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    sent: list[dict] = []

    async def _hook(alert: dict) -> None:
        sent.append(alert)

    # A copy: the settings test saves its own.
    monkeypatch.setattr(state, "MONITORING_CONFIG", dict(state.MONITORING_CONFIG))
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _hook)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    monkeypatch.setitem(state.MONITORING_CONFIG, SCOPE, "network_links")
    monkeypatch.setitem(state.MONITORING_CONFIG, "critical_links_auto", False)
    monitoring.clear_critical_interface_cache()
    port_links.clear()
    yield sent
    monitoring.clear_critical_interface_cache()
    port_links.clear()


def _neighbor(interface: str, name: str, platform: str, protocol: str = "cdp", **fields) -> dict:
    return {
        "source_host_id": 0,
        "source_ip": "192.0.2.90",
        "local_interface": interface,
        "remote_device_name": name,
        "remote_ip": "",
        "remote_interface": "",
        "protocol": protocol,
        "remote_platform": platform,
        **fields,
    }


PC_NEIGHBOR = _neighbor("GigabitEthernet1/0/5", "desk-pc-1", "Windows 11 Pro", "lldp")
SWITCH_NEIGHBOR = _neighbor("TenGigabitEthernet1/1/1", "core-a.example.com", "cisco C9500-24Y4C")


async def _catalyst(*neighbors: dict) -> tuple[int, int]:
    """A Catalyst whose neighbors were read once and have aged out since."""
    group_id, host_id = await add_host("cisco_ios")
    await topology._write_links_and_stats(host_id, [{**n, "source_host_id": host_id} for n in neighbors], [])
    await topology._write_links_and_stats(host_id, [], [])
    return group_id, host_id


async def _count_alert(host_id: int) -> dict | None:
    return (await open_alerts(host_id)).get(f"{host_id}:interface_down:status")


async def _dashboard_count(host_id: int, table: list[dict]) -> int:
    down = sum(1 for i in table if i["status"] == "down")
    await db.create_monitoring_poll(host_id, if_down_count=down, if_details=json.dumps(table))
    rows = [r for r in await db.get_latest_monitoring_polls(limit=None) if r["host_id"] == host_id]
    assert await monitoring.annotate_interface_down_scope(rows) == "network_links"
    return rows[0]["if_down_alert_count"]


# ── The Dashboard's cost ─────────────────────────────────────────────────────


async def _down_hosts(group_id: int, first: int, count: int) -> list[int]:
    """Switches of 48 ports, each with its uplink and a desk PC's port down."""
    table = [_if(5, PC, "down"), _if(49, UPLINK, "down")]
    table += [_if(100 + n, f"Gi1/0/{n}") for n in range(6, 52)]
    host_ids = []
    for n in range(first, first + count):
        address = f"2001:db8::{n + 1:x}"
        host_id = await db.add_host(group_id, f"switch-{n:04}", address, "cisco_ios")
        neighbors = [{**nb, "source_host_id": host_id} for nb in (PC_NEIGHBOR, SWITCH_NEIGHBOR)]
        await topology._write_links_and_stats(host_id, neighbors, [])
        await db.create_monitoring_poll(host_id, if_down_count=2, if_details=json.dumps(table))
        host_ids.append(host_id)
    return host_ids


async def test_the_dashboard_reads_down_ports_in_a_fixed_number_of_statements(monkeypatch):
    """The statements of a Dashboard summary do not grow with the hosts that
    have a down port. ``pytest -s`` shows the time of the down port query."""
    await db.init_db()
    group_id = await db.create_group("switches")

    async def _measured() -> tuple[list[str], dict[int, int]]:
        # A first build, so that only the two memories cleared here are cold
        # in one measurement and not in the other.
        await app_module._build_dashboard()
        monitoring.clear_critical_interface_cache()
        port_links.clear()
        with statements_counted(monkeypatch) as seen:
            payload = await app_module._build_dashboard()
        rows = payload.value["device_health"]
        return seen, {r["host_id"]: r["if_down_alert_count"] for r in rows}

    host_ids = await _down_hosts(group_id, 0, 3)
    few, counts = await _measured()
    assert counts == dict.fromkeys(host_ids, 1)

    host_ids += await _down_hosts(group_id, 3, 397)
    many, counts = await _measured()
    assert counts == dict.fromkeys(host_ids, 1)
    assert len(many) == len(few)

    times = []
    for _ in range(5):
        started = time.perf_counter()
        down = await db.list_down_interfaces(host_ids)
        times.append(time.perf_counter() - started)
    assert len(down) == 2 * len(host_ids)
    print(f"list_down_interfaces, {len(host_ids)} hosts: best of 5 {min(times) * 1000:.1f} ms")


# ── What a neighbor is ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("neighbor", "expected"),
    [
        ({"platform": "cisco C9300-48P", "protocol": "cdp"}, "network"),
        ({"platform": "Cisco IOS XE Software, Catalyst 9500", "protocol": "lldp"}, "network"),
        ({"platform": "FortiGate-100F", "protocol": "lldp"}, "network"),
        ({"platform": "Arista Networks EOS, Linux", "protocol": "lldp"}, "network"),
        ({"platform": "Meraki MR46 Cloud Managed AP", "protocol": "lldp"}, "network"),
        ({"capabilities": "B, R", "protocol": "lldp"}, "network"),
        ({"product": "wireless"}, "network"),
        ({"product": "camera"}, "end_device"),
        ({"platform": "Cisco IP Phone 8851", "capabilities": "Host Phone", "protocol": "cdp"}, "end_device"),
        ({"name": "SEP001122334455", "protocol": "cdp"}, "end_device"),
        ({"platform": "HP LaserJet M507", "protocol": "lldp"}, "end_device"),
        # A hypervisor bridges, and is still a server.
        ({"platform": "VMware ESX Releasebuild", "capabilities": "B", "protocol": "lldp"}, "end_device"),
        # A host LLDP agent that says nothing but its name.
        ({"name": "desk-pc-1", "protocol": "lldp"}, "end_device"),
        ({"name": "thing-1", "platform": "Model 7", "protocol": "cdp"}, "unknown"),
    ],
)
def test_classification(neighbor, expected):
    assert neighbor_kind.classify(neighbor) == expected


def test_an_inventory_host_decides_before_the_text():
    neighbor = {"name": "x", "platform": "Linux", "protocol": "lldp"}
    assert neighbor_kind.classify(neighbor, {"device_type": "cisco_ios"}) == "network"
    assert neighbor_kind.classify(neighbor, {"device_category": "server"}) == "end_device"


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Port-channel1", True), ("Po1", True), ("ae0", True), ("Gi1/0/1", False), ("Port 3", False)],
)
def test_port_channel_names(name, expected):
    assert port_links.is_port_channel(name) is expected


# ── Catalyst ─────────────────────────────────────────────────────────────────


async def test_an_unplugged_pc_is_no_problem_on_a_catalyst(_fresh):
    group_id, host_id = await _catalyst(PC_NEIGHBOR, SWITCH_NEIGHBOR)
    table = [_if(5, PC, "down"), _if(9, SILENT, "down"), _if(49, UPLINK)]
    await evaluate(host_id, group_id, _result(host_id, table))
    assert await open_alerts(host_id) == {} and _fresh == []
    assert await _dashboard_count(host_id, table) == 0


async def test_a_lost_uplink_counts_after_its_neighbor_aged_out():
    group_id, host_id = await _catalyst(PC_NEIGHBOR, SWITCH_NEIGHBOR)
    assert await db.get_topology_links_for_host(host_id) == []
    table = [_if(5, PC, "down"), _if(49, UPLINK, "down")]
    await evaluate(host_id, group_id, _result(host_id, table))
    alert = await _count_alert(host_id)
    assert alert and alert["message"] == f"1 interface(s) down: {UPLINK}"
    assert await _dashboard_count(host_id, table) == 1
    # Back up: the alert resolves, though the PC is still unplugged.
    await evaluate(host_id, group_id, _result(host_id, [_if(5, PC, "down"), _if(49, UPLINK)]))
    assert await _count_alert(host_id) is None


async def test_a_new_neighbor_replaces_the_remembered_one():
    _group, host_id = await _catalyst(SWITCH_NEIGHBOR)
    assert (await monitoring.port_verdicts(host_id, [UPLINK]))[UPLINK].counts
    await topology._write_links_and_stats(
        host_id, [{**PC_NEIGHBOR, "local_interface": UPLINK, "source_host_id": host_id}], []
    )
    verdict = (await monitoring.port_verdicts(host_id, [UPLINK]))[UPLINK]
    assert (verdict.counts, verdict.reason, verdict.neighbor) == (False, "end_device", "desk-pc-1")


async def test_a_critical_port_counts_whatever_is_on_it():
    group_id, host_id = await _catalyst(PC_NEIGHBOR)
    await _flag(host_id, PC)
    table = [_if(5, PC, "down")]
    await evaluate(host_id, group_id, _result(host_id, table))
    found = await open_alerts(host_id)
    assert f"{host_id}:interface_down:status" in found
    assert any(a["metric"] == "interface_critical_down" for a in found.values())
    assert await _dashboard_count(host_id, table) == 1


async def test_a_port_channel_and_its_member_count():
    group_id, host_id = await _catalyst()
    check = layer2_health.LACP_MEMBER
    # LACP read, with nothing wrong.
    lacp_read = {check.result_key: {"source": "x", "vendor": "x", check.items_key: [], "down_count": 0}}
    lacp = {**lacp_read, layer2_health.MEMBER_PORTS_KEY: [{"if_index": 24, "aggregate": 100}]}
    up = [_if(24, TRUNK), _if(100, "Po1")]
    await evaluate(host_id, group_id, _result(host_id, up, **lacp))
    # The member drops; a restart has forgotten the LACP state read before.
    down = [_if(24, TRUNK, "down"), _if(100, "Po1", "down")]
    port_links.clear()
    await evaluate(host_id, group_id, _result(host_id, down, **lacp_read))
    alert = await _count_alert(host_id)
    assert alert and alert["message"] == f"2 interface(s) down: {TRUNK}, Po1"
    verdicts = await monitoring.port_verdicts(host_id, [TRUNK, "Po1"])
    assert [v.reason for v in verdicts.values()] == ["port_channel_member", "port_channel"]
    # Up outside every port-channel: it was taken out.
    await evaluate(host_id, group_id, _result(host_id, up, **lacp_read))
    assert not (await monitoring.port_verdicts(host_id, [TRUNK]))[TRUNK].counts


async def _trap_action(host_id: int, if_index: int) -> bool:
    rule = next(r for r in await trap_rules.get_rules() if r.builtin and r.metric == "trap_link_down")
    return await trap_rules._counted(True, rule, host_id, f"ifIndex {if_index}")


async def test_a_link_down_trap_follows_the_choice(monkeypatch):
    group_id, host_id = await _catalyst(PC_NEIGHBOR, SWITCH_NEIGHBOR)
    names = {5: PC, 49: UPLINK}

    async def _stats(_host_id):
        return [{"if_index": i, "if_name": n} for i, n in names.items()]

    monkeypatch.setattr(db, "get_interface_stats_for_host", _stats)
    assert await _trap_action(host_id, 5) is False
    assert await _trap_action(host_id, 49) is True
    assert await _trap_action(host_id, 77) is False
    monkeypatch.setitem(state.MONITORING_CONFIG, SCOPE, "all")
    assert await _trap_action(host_id, 5) is True

    # One raised before the choice was made closes at the next poll, and says why.
    keys = {i: trap_rules.link_down_key(host_id, i) for i in names}
    for key in keys.values():
        await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=None,
            alert_type="trap",
            metric="trap_link_down",
            message="Interface down",
            severity="warning",
            dedup_key=key,
        )
    monkeypatch.setitem(state.MONITORING_CONFIG, SCOPE, "network_links")
    await evaluate(host_id, group_id, _result(host_id, [_if(5, PC, "down"), _if(49, UPLINK, "down")]))
    found = await open_alerts(host_id)
    assert keys[49] in found and keys[5] not in found
    closed = next(a for a in await db.get_monitoring_alerts(host_id=host_id) if a["dedup_key"] == keys[5])
    assert closed["resolved_by"] == port_links.NOT_COUNTED_BY


# ── Meraki ───────────────────────────────────────────────────────────────────


def _meraki_neighbor(port: str, **fields) -> dict:
    return {"serial": SERIAL, "port": port, "protocol": "lldp", **fields}


async def _meraki_source() -> dict:
    org = await db.create_meraki_org("Example Retail", org_id=alerts_sample.ORG_ID, api_key="k")
    assert org
    neighbors = [
        _meraki_neighbor("5", name="desk-pc-1", platform="Windows 11 Pro"),
        _meraki_neighbor("24", name="core-a", platform="cisco C9500-24Y4C"),
    ]
    await port_links.record_meraki(org["id"], {"neighbors": neighbors, "channels": {SERIAL: {"30": "agg-1"}}})
    # The next collection sees none of them.
    await port_links.record_meraki(org["id"], {"neighbors": [], "channels": {}})
    return org


def _port_down(org_ref: int, port: object, **fields) -> dict:
    payload = alerts_sample.webhook_payload(
        alert_type="Switch port disconnected",
        alert_type_id="port_disconnected",
        alert_level="warning",
        serial=SERIAL,
        name="access-sw-1",
        model="MS225-48LP",
        alert_data={"portNum": port},
        **fields,
    )
    event = alerts.from_webhook(payload, org_ref=org_ref, org={"name": "Example"})
    assert event
    return event


async def _meraki_row() -> dict:
    (row,) = await db.list_meraki_alerts(limit=10)
    return row


async def test_an_unplugged_pc_is_no_problem_on_a_meraki_switch(_fresh):
    org = await _meraki_source()
    result = await meraki_routes.ingest([_port_down(org["id"], 5)])
    assert result["new"] == 1 and result["alerted"] == 0 and _fresh == []
    assert (await _meraki_row())["alert_via"] == db.VIA_PORT_NOT_COUNTED


@pytest.mark.parametrize("port", [24, 30])
async def test_a_lost_uplink_or_aggregated_port_counts_on_a_meraki_switch(port):
    org = await _meraki_source()
    assert (await meraki_routes.ingest([_port_down(org["id"], port)]))["alerted"] == 1


async def test_a_lost_uplink_is_raised_while_a_pc_is_unplugged_on_the_same_switch():
    """Meraki alerts of one switch and condition share a row."""
    org = await _meraki_source()
    assert (await meraki_routes.ingest([_port_down(org["id"], 5)]))["alerted"] == 0
    assert (await meraki_routes.ingest([_port_down(org["id"], 5)]))["alerted"] == 0
    assert (await meraki_routes.ingest([_port_down(org["id"], 24)]))["alerted"] == 1
    assert (await _meraki_row())["alert_via"] != db.VIA_PORT_NOT_COUNTED


async def test_changing_the_choice_closes_the_open_meraki_alert(monkeypatch):
    org = await _meraki_source()
    monkeypatch.setitem(state.MONITORING_CONFIG, SCOPE, "all")
    assert (await meraki_routes.ingest([_port_down(org["id"], 5)]))["alerted"] == 1
    monkeypatch.setitem(state.MONITORING_CONFIG, SCOPE, "network_links")
    await meraki_routes.close_ports_not_counted()
    assert (await _meraki_row())["alert_via"] == db.VIA_PORT_NOT_COUNTED
    assert await db.list_open_monitoring_alert_keys(None, alert_type="meraki_alert", include_held=True) == []


async def test_an_snmp_polled_meraki_switch_uses_what_its_source_saw():
    org = await _meraki_source()
    _group, host_id = await add_host("cisco_meraki")
    conn = await db.get_db()
    try:
        await conn.execute("UPDATE hosts SET serial_number = ? WHERE id = ?", (SERIAL, host_id))
        await conn.commit()
    finally:
        await conn.close()
    port_links.clear()
    index = await port_links.load()
    assert index.host_device == {host_id: (org["id"], SERIAL)}
    assert index.verdict(host_id, "Port 24").reason == "network"
    assert index.verdict(host_id, "GigabitEthernet1/0/5").reason == "end_device"
    assert index.verdict(host_id, "Port 7").reason == "unknown"


@pytest.mark.parametrize(
    ("fields", "down"),
    [
        ({"alert_type": "port_disconnected", "title": "Switch port disconnected"}, True),
        ({"alert_type": "portDown", "title": "A port went down"}, True),
        ({"alert_type": "port_error", "title": "Port CRC errors, link down"}, False),
        ({"alert_type": "poe_port_down", "title": "PoE port power down"}, False),
        ({"alert_type": "uplink_port_down", "title": "Uplink port down"}, False),
        ({"alert_type": "port_down", "title": "Port down", "product_type": "appliance"}, False),
    ],
)
def test_only_a_lost_switch_link_is_held_back(fields, down):
    assert switch_diagnostics.is_port_down({"device_model": "MS225-48LP", **fields}) is down


def test_every_port_an_alert_names_is_read():
    assert switch_diagnostics.ports_of({"detail": {"alert_data": {"ports": [5, "24"]}}}) == {"5", "24"}
    assert switch_diagnostics.ports_of({"title": "Port 5 disconnected"}) == {"5"}
    # A list the text only sums up: not one port, so the alert is raised.
    assert switch_diagnostics.ports_of({"title": "Port 5 and 24 disconnected"}) == set()


def test_a_collection_yields_what_each_port_links_to():
    raw = build_sample_raw()
    net_id, detail = next((n, d) for n, d in raw["networks_detail"].items() if d.get("stacks"))
    serial = detail["stacks"][0]["serials"][0]
    detail["link_aggregations"] = [
        {"id": "agg-1", "switchPorts": [{"serial": serial, "portId": "1"}, {"serial": serial, "portId": "2"}]}
    ]
    links = build_snapshot(raw)["port_links"]
    assert links["channels"][serial] == {"1": "agg-1", "2": "agg-1"}, net_id
    core = [n for n in links["neighbors"] if n["name"] == "core-sw1.example.net"]
    assert core and all(neighbor_kind.classify(n) == "network" for n in core)


# ── Settings, a new install and an upgrade ───────────────────────────────────


async def _migrate() -> dict | None:
    migration = importlib.import_module("routes.migrations.0245_interface_down_scope_new_install")
    conn = await db.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    return await db.get_auth_setting("monitoring")


async def test_a_new_install_starts_on_network_links():
    await db.init_db()
    stored = await _migrate()
    assert stored == {SCOPE: "network_links"}
    assert state._sanitize_monitoring_config(stored)[SCOPE] == "network_links"


@pytest.mark.parametrize("saved", [None, {SCOPE: "critical"}, {"enabled": True}])
async def test_an_upgrade_keeps_its_choice(saved):
    await db.init_db()
    await db.create_user("example-admin", "hash", "salt", role="admin")
    if saved is not None:
        await db.set_auth_setting("monitoring", saved)
    assert await _migrate() == saved
    assert state._sanitize_monitoring_config(saved)[SCOPE] == (saved or {}).get(SCOPE, "all")


async def test_an_upgrade_remembers_the_uplinks_it_knew():
    _group, host_id = await add_host("cisco_ios")
    await topology._write_links_and_stats(host_id, [{**SWITCH_NEIGHBOR, "source_host_id": host_id}], [])
    conn = await db.get_db()
    try:
        await conn.execute("DELETE FROM port_last_links")
        await conn.commit()
        migration = importlib.import_module("routes.migrations.0244_port_last_links")
        await migration.up(conn)
        await migration.up(conn)
    finally:
        await conn.close()
    port_links.clear()
    assert (await monitoring.port_verdicts(host_id, [UPLINK]))[UPLINK].reason == "network"


async def test_loading_old_sqlite_data_keeps_every_interface(tmp_path, monkeypatch):
    await db.init_db()
    await _migrate()
    source = tmp_path / "old.db"
    with sqlite3.connect(source) as old:
        for table in sqlite_tool.TABLE_ORDER:
            old.execute(f"CREATE TABLE {table} (id INTEGER)")

    async def _no_sequences(_conn) -> None:
        """The tool cannot reset the sequence of a table with no rows."""

    monkeypatch.setattr(sqlite_tool, "_set_sequences", _no_sequences)
    assert await sqlite_tool.migrate(str(source), db.APP_DATABASE_URL, False, False) == 0
    assert await db.get_auth_setting("monitoring") is None


def test_the_setting_and_the_device_page(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    config = admin.get("/api/admin/monitoring").json()
    assert config[SCOPE] == "all"
    saved = admin.put("/api/admin/monitoring", json={**config, SCOPE: "network_links"})
    assert saved.status_code == 200, saved.text
    # A caller that does not know the setting leaves it alone.
    without = {k: v for k, v in config.items() if k != SCOPE}
    assert admin.put("/api/admin/monitoring", json=without).status_code == 200
    assert admin.get("/api/admin/monitoring").json()[SCOPE] == "network_links"

    _group, host_id = _host_via_api(admin, "links-north", "192.0.2.110")

    async def _stats(_host_id):
        return [{"if_index": 9, "if_name": SILENT}, {"if_index": 100, "if_name": "Po1"}]

    monkeypatch.setattr(db, "get_interface_stats_for_host", _stats)
    body = admin.get(f"/api/monitoring/hosts/{host_id}/critical-interfaces").json()
    assert body["ports"] == [
        {"if_name": SILENT, "counts": False, "reason": "unknown", "neighbor": ""},
        {"if_name": "Po1", "counts": True, "reason": "port_channel", "neighbor": ""},
    ]
