"""Down root cause beyond the neighbor links (Known gap 12).

Covers, with invented data:
  * manual dependencies - a host's "depends on" parents and its group's in
    the classifier (``host_reachability.classify``), cycle refusal, the
    host down sweep and the API (validation, scope of the answer)
  * API-collected entities - each vendor's hierarchy from the sample
    snapshots in their stored shape (``entity_dependencies``), the
    decision (``entity_root_cause.decide``) and the tracker: one alert for
    the root cause naming what is behind it, none for the dependants, a
    dependant alerting once its root cause recovers, an inventory host as
    the root cause of the entity matched to it
  * correlation - a neighbor's routing / interface alert tied to the host
    down alert of the device it names (``neighbor_alerts``)
"""

from __future__ import annotations

import copy
import re

import netcontrol.app as app_module
import netcontrol.routes.state as state
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol import host_reachability as hr, neighbor_alerts
from netcontrol.integrations import availability
from netcontrol.integrations.cato import events_feed, sample as cato_sample
from netcontrol.integrations.entity_dependencies import dependency_graph, entity_key, host_key
from netcontrol.routes import entity_root_cause, monitoring, vendor_alerts
from netcontrol.routes.monitoring import _track_availability_from_poll

from mcp_helpers import admin_client, user_client
from stored_notices import capture_stored_notices
from test_topology_availability import SNAPSHOTS

T0 = "2026-02-01 00:00:00"
T1 = "2026-02-02 00:00:00"
T2 = "2026-02-03 00:00:00"
T3 = "2026-02-04 00:00:00"

# ── Manual dependencies in the classifier (pure) ─────────────────────────────


def test_manual_parent_is_a_way_in_for_a_host_with_no_links():
    # 5 (a WAN router) has no links; 6 and 7 depend on it.
    result = hr.classify({5, 6, 7}, {}, {6: {5}, 7: {5}})
    assert result[5] == hr.Reachability(5, True, unreachable=(6, 7))
    assert result[6].behind == (5,) and result[7].behind == (5,)


def test_manual_parent_is_one_way_only():
    # 6 depends on 5; 5 down alone stays its own root cause, 6 down alone too.
    assert hr.classify({5}, {}, {6: {5}})[5] == hr.Reachability(5, True)
    assert hr.classify({6}, {}, {6: {5}})[6] == hr.Reachability(6, True)


def test_host_with_an_up_link_is_a_root_cause_despite_a_down_parent():
    links = hr.neighbor_map([(6, 8)])
    result = hr.classify({5, 6}, links, {6: {5}})
    assert result[6].root_cause and result[5].root_cause


def test_two_parents_are_redundant_paths():
    result = hr.classify({1, 3}, {}, {3: {1, 2}})
    assert result[3].root_cause  # 2 is still up
    result = hr.classify({1, 2, 3}, {}, {3: {1, 2}})
    assert result[3].behind == (1, 2)


def test_isolated_ring_prefers_the_manual_parent_as_root_cause():
    # 5 and 6 are linked and 5 depends on 6: with both down and no other
    # way in, the tie on links would pick the lowest id (5); the parent wins.
    links = hr.neighbor_map([(5, 6)])
    result = hr.classify({5, 6}, links, {5: {6}})
    assert result[6].root_cause and result[5].behind == (6,)


def test_dependency_cycle_is_found():
    assert hr.dependency_cycle({1: {2}, 2: {3}, 3: {1}}) == [1, 2, 3, 1]
    assert hr.dependency_cycle({1: {2}, 2: {3}, 4: {3}}) == []
    assert hr.dependency_cycle({}) == []


# ── Vendor hierarchies (pure, sample snapshots in the stored shape) ──────────


def _classify(provider: str, snapshot: dict, down_hosts: dict[int, str] | None = None):
    entities = [e.as_dict() for e in availability.extract_entity_states(provider, 1, snapshot)]
    ways_in, upstream = dependency_graph(provider, snapshot, entities)
    down = {entity_key(e["entity_type"], e["entity_id"]) for e in entities if e["state"] == "down"}
    down |= {host_key(h) for h in down_hosts or {}}
    return hr.classify_groups(down, ways_in, upstream=upstream), entities


def _set_status(snapshot: dict, status: str, *node_ids: str) -> dict:
    snapshot = copy.deepcopy(snapshot)
    for node in snapshot["nodes"]:
        if node["id"] in node_ids:
            node["status"] = status
    return snapshot


def test_meraki_network_devices_are_behind_their_down_appliance():
    result, _ = _classify("meraki", SNAPSHOTS["meraki"]())
    root = result["device:d:Q2MX-0005-0001"]
    assert root.root_cause
    behind = set(root.unreachable)
    assert {"device:d:Q2SW-0005-0001", "device:d:Q2AP-0005-0001"} <= behind
    assert all(result[k].behind == ("device:d:Q2MX-0005-0001",) for k in behind)
    # The failed WAN2 of a network whose appliance is up is its own root cause.
    assert result["uplink:uplink:w:Q2MX-0003-0001:wan2>d:Q2MX-0003-0001:wan2"].root_cause


def test_meraki_switch_behind_its_upstream_switch_by_the_link_layer():
    # HQ: MX - SW1 - SW2 (stacked with SW1) - SW3, access points on each switch.
    # SW1 and everything past it on SW2 and SW3 down, the MX and SW1's own
    # access points up. Links count both ways (redundant paths), so SW2 is
    # behind only once all its other neighbors are down too. What is on SW2
    # and SW3 is read from the sample's links: its access points change.
    snapshot = SNAPSHOTS["meraki"]()
    sw1, sw2, sw3 = (f"d:Q2SW-0000-{n:04d}" for n in (1, 2, 3))
    links = [{e["a"], e["b"]} for e in snapshot["edges"] if e["kind"] in ("lan", "stack")]
    past_sw1 = set().union(*(link for link in links if link & {sw2, sw3})) - {sw1}
    assert {sw2, sw3} < past_sw1  # the switches, and access points on them
    result, _ = _classify("meraki", _set_status(snapshot, "offline", sw1, *past_sw1))
    assert result[f"device:{sw1}"].root_cause  # the MX is up
    for node_id in sorted(past_sw1):
        assert result[f"device:{node_id}"].behind == (f"device:{sw1}",), node_id
    # With SW3 still up, SW2 has a way in: it is a root cause itself.
    result, _ = _classify("meraki", _set_status(snapshot, "offline", sw1, *(past_sw1 - {sw3})))
    assert result[f"device:{sw2}"].root_cause


def test_meraki_device_without_links_is_behind_the_network_appliance():
    snapshot = _set_status(SNAPSHOTS["meraki"](), "offline", "d:Q2MX-0006-0001", "d:Q2AP-0006-0001")
    snapshot["edges"] = [e for e in snapshot["edges"] if "Q2AP-0006-0001" not in (e["a"] + e["b"])]
    result, _ = _classify("meraki", snapshot)
    assert result["device:d:Q2AP-0006-0001"].behind == ("device:d:Q2MX-0006-0001",)


def test_cato_socket_and_tunnel_are_behind_their_down_site():
    result, _ = _classify("cato", SNAPSHOTS["cato"]())
    site = result["site:1003"]
    assert site.root_cause
    assert {"device:d:5004", "tunnel:vpn:d:5004>cato:cloud:Cato tunnel"} <= set(site.unreachable)


def test_cato_second_socket_of_an_ha_pair_is_behind_the_primary():
    snapshot = _set_status(SNAPSHOTS["cato"](), "offline", "d:5001", "d:5002")
    result, _ = _classify("cato", snapshot)
    assert result["device:d:5001"].root_cause  # its site is up
    assert result["device:d:5002"].behind == ("device:d:5001",)


def test_opnsense_tunnels_are_behind_the_gateways_only_when_every_one_is_down():
    snapshot = SNAPSHOTS["opnsense"]()
    result, entities = _classify("opnsense", snapshot)
    tunnels = [entity_key(e["entity_type"], e["entity_id"]) for e in entities if e["entity_type"] == "tunnel"]
    down_tunnel = next(k for k in tunnels if k in result)
    assert result[down_tunnel].root_cause  # WAN_GW is up
    for edge in snapshot["edges"]:
        if edge["kind"] == "uplink":
            edge["status"] = "failed"
    result, _ = _classify("opnsense", snapshot)
    assert not result[down_tunnel].root_cause
    assert all(k.startswith("uplink:") for k in result[down_tunnel].behind)


def test_cloud_vpn_connection_is_behind_its_down_gateway():
    snapshot = _set_status(SNAPSHOTS["aws"](), "offline", "tgw:tgw-0910ba100001")
    for edge in snapshot["edges"]:
        if edge["kind"] == "vpn":
            edge["status"] = "unreachable"
    result, _ = _classify("aws", snapshot)
    assert result["device:tgw:tgw-0910ba100001"].root_cause
    vpn = next(k for k in result if k.startswith("vpn_connection:"))
    assert result[vpn].behind == ("device:tgw:tgw-0910ba100001",)


def test_appgate_appliance_is_behind_its_down_site():
    result, _ = _classify("appgate", SNAPSHOTS["appgate"]())
    root = next(c for c in result.values() if c.root_cause)
    assert root.host_id.startswith("site:") and any(k.startswith("device:") for k in root.unreachable)


def test_entity_of_a_down_inventory_host_is_behind_it():
    snapshot = SNAPSHOTS["meraki"]()
    next(n for n in snapshot["nodes"] if n["id"] == "d:Q2MX-0005-0001")["inventory"] = {"host_id": 77}
    result, _ = _classify("meraki", snapshot, {77: "branch-mx"})
    assert result["host:77"].root_cause
    assert result["device:d:Q2MX-0005-0001"].behind == ("host:77",)
    assert result["device:d:Q2SW-0005-0001"].behind == ("host:77",)


# ── The decision (pure) ──────────────────────────────────────────────────────


def _entities(provider: str, snapshot: dict) -> list[dict]:
    return [e.as_dict() for e in availability.extract_entity_states(provider, 1, snapshot)]


def test_decision_holds_the_dependants_and_names_them_on_the_root_cause():
    snapshot = SNAPSHOTS["cato"]()
    decision, values = entity_root_cause.decide("cato", snapshot, _entities("cato", snapshot), {}, {})
    assert ("device", "d:5004") in decision.held
    assert decision.notes[("site", "1003")].startswith("; 2 behind it are unreachable: Branch-Denver")
    assert values[("device", "d:5004")] == {"keys": ["site:1003"], "names": ["Branch-Denver"]}
    assert decision.released == []


def test_dependant_recovering_while_its_parent_stays_down_is_not_released():
    snapshot = SNAPSHOTS["cato"]()
    stored = {("device", "d:5004"): {"keys": ["site:1003"], "names": ["Branch-Denver"]}}
    up = _set_status(snapshot, "online", "d:5004")
    decision, values = entity_root_cause.decide("cato", up, _entities("cato", up), {}, stored)
    assert decision.released == [] and ("device", "d:5004") not in values


def test_dependant_still_down_when_its_parent_recovers_is_released():
    snapshot = SNAPSHOTS["cato"]()
    for site in snapshot["sites"]:
        if site["id"] == "1003":
            site["status"] = "online"
    stored = {("device", "d:5004"): {"keys": ["site:1003"], "names": ["Branch-Denver"]}}
    decision, values = entity_root_cause.decide("cato", snapshot, _entities("cato", snapshot), {}, stored)
    assert [r["entity_id"] for r in decision.released] == ["d:5004"]
    assert decision.released[0]["was_behind"] == ["Branch-Denver"]
    assert ("device", "d:5004") not in values
    # Not twice when its own transition alerts in the same collection.
    decision, _ = entity_root_cause.decide(
        "cato", snapshot, _entities("cato", snapshot), {}, stored, [("device", "d:5004")]
    )
    assert decision.released == []


def test_decision_stores_the_inventory_host_an_entity_is_behind():
    snapshot = SNAPSHOTS["cato"]()
    next(n for n in snapshot["nodes"] if n["id"] == "d:5004")["inventory"] = {"host_id": 41}
    _decision, values = entity_root_cause.decide(
        "cato", snapshot, _entities("cato", snapshot), {41: "denver-socket"}, {}
    )
    assert values[("device", "d:5004")]["hosts"] == [41]
    assert "denver-socket" in values[("device", "d:5004")]["names"]


# ── The tracker (database) ───────────────────────────────────────────────────


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    capture_stored_notices(monkeypatch, _capture)
    return events


def _meraki_with(status: str, *node_ids: str) -> dict:
    return _set_status(SNAPSHOTS["meraki"](), status, *node_ids)


# Every device of one sample network: its appliance and what is behind it.
_BRANCH = (
    "d:Q2MX-0001-0001",
    *(f"d:Q2SW-0001-000{n}" for n in (1, 2, 3)),
    *(f"d:Q2AP-0001-000{n}" for n in (1, 2, 3, 4)),
)


async def test_one_alert_for_the_root_cause_then_a_dependant_alerts_when_it_comes_back(notifications):
    await db_module.init_db()
    await tracking.record_snapshot_states("meraki", 61, SNAPSHOTS["meraki"](), now=T0)
    result = await tracking.record_snapshot_states("meraki", 61, _meraki_with("offline", *_BRANCH), now=T1)
    keys = [e["dedup_key"] for e in notifications]
    assert keys == ["topo:meraki:61:device:d:Q2MX-0001-0001"]
    assert "behind it are unreachable" in notifications[0]["message"]
    assert result["held_behind"] >= 3
    stored = await db_module.list_topology_entity_behind("meraki", 61)
    assert stored[("device", "d:Q2SW-0001-0001")]["keys"] == ["device:d:Q2MX-0001-0001"]

    # The appliance answers again; one switch stays down: it alerts on its own.
    notifications.clear()
    still = _meraki_with("offline", "d:Q2SW-0001-0002")
    await tracking.record_snapshot_states("meraki", 61, still, now=T2)
    assert [e["dedup_key"] for e in notifications] == ["topo:meraki:61:device:d:Q2SW-0001-0002"]
    assert "was unreachable behind" in notifications[0]["message"]
    stored = await db_module.list_topology_entity_behind("meraki", 61)
    assert not any(key[1].startswith("d:Q2SW-0001") for key in stored)
    # The sample's Dallas network is down throughout: still behind its appliance.
    assert stored[("device", "d:Q2SW-0005-0001")]["keys"] == ["device:d:Q2MX-0005-0001"]

    # Availability is recorded truthfully: the switch was down from T1.
    transitions = await db_module.get_topology_transitions(
        provider="meraki", org_ref=61, entity_id="d:Q2SW-0001-0002", days=3650
    )
    assert [t["new_state"] for t in transitions][:1] == ["down"]

    # Nothing new: no alert again.
    notifications.clear()
    await tracking.record_snapshot_states("meraki", 61, still, now=T3)
    assert notifications == []


async def _host(group_id: int, name: str, last_octet: int) -> int:
    return await db_module.add_host(group_id, name, f"192.0.2.{last_octet}", address_confirmed=True)


async def _poll(host_id: int, status: str) -> None:
    poll_id = await db_module.create_monitoring_poll(host_id, poll_status=status)
    await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)


async def _fail(*host_ids: int) -> None:
    for _ in range(2):
        for host_id in host_ids:
            await _poll(host_id, "error")


@pytest.fixture
def sweep(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 15)


async def _open_host_alerts() -> dict[int, dict]:
    return {
        r["host_id"]: r for r in await db_module.get_monitoring_alerts(acknowledged=False) if r["metric"] in hr.METRICS
    }


async def test_inventory_host_is_the_root_cause_of_its_entity(notifications, sweep):
    await db_module.init_db()
    group = await db_module.create_group("root-cause-entity")
    mx = await _host(group, "branch-mx-01", 31)
    await _poll(mx, "ok")
    base = SNAPSHOTS["meraki"]()
    next(n for n in base["nodes"] if n["id"] == "d:Q2MX-0001-0001")["inventory"] = {"host_id": mx}
    await tracking.record_snapshot_states("meraki", 62, base, now=T0)
    await _fail(mx)
    await monitoring._evaluate_host_reachability([])

    down = copy.deepcopy(base)
    for node in down["nodes"]:
        if node["id"] in _BRANCH:
            node["status"] = "offline"
    await tracking.record_snapshot_states("meraki", 62, down, now=T1)
    # The inventory host's own alert is the page; the entity raises nothing.
    assert [e for e in notifications if "Q2MX-0001-0001" in e["dedup_key"]] == []
    assert not any(
        a["alert_type"] == "topology_availability" for a in await db_module.get_monitoring_alerts(host_id=mx)
    )
    stored = await db_module.list_topology_entity_behind("meraki", 62)
    assert stored[("device", "d:Q2MX-0001-0001")]["hosts"] == [mx]

    await monitoring._evaluate_host_reachability([])
    message = (await _open_host_alerts())[mx]["message"]
    assert message.endswith("collected entities are down behind it")


async def test_down_polled_cato_socket_alerts_once(notifications, sweep, monkeypatch):
    """A Socket polled by Plexus and collected from Cato is one device: while
    its host is down, host_down is the only alert and the only notification."""
    await db_module.init_db()
    pages: list[dict] = []

    async def _page(alert: dict) -> None:
        pages.append(alert)

    # The notifications of stored monitoring alerts (an entity's included).
    monkeypatch.setattr("routes.db.monitoring._alert_created_hook", _page)
    group = await db_module.create_group("root-cause-cato-socket")
    socket = await db_module.add_host(
        group, "denver-socket", "192.0.2.33", device_type="cato_socket", address_confirmed=True
    )
    await _poll(socket, "ok")
    down = SNAPSHOTS["cato"]()  # Branch-Denver: its one Socket, site and tunnel are down.
    next(n for n in down["nodes"] if n["id"] == "d:5004")["inventory"] = {"host_id": socket}
    up = _set_status(down, "online", "d:5004")
    next(s for s in up["sites"] if s["id"] == "1003")["status"] = "online"
    for edge in up["edges"]:
        if edge["a"] == "d:5004":
            edge["status"] = "reachable"
    await tracking.record_snapshot_states("cato", 65, up, now=T0)

    await _fail(socket)
    await monitoring._evaluate_host_reachability([])
    await tracking.record_snapshot_states("cato", 65, down, now=T1)
    await monitoring._evaluate_host_reachability([])

    alerts = await db_module.get_monitoring_alerts(host_id=socket, acknowledged=False)
    assert [a["metric"] for a in alerts] == ["host_down"]
    # The Socket, its site and its tunnel are counted on it.
    assert alerts[0]["message"].endswith("; 3 collected entities are down behind it")
    assert [p["metric"] for p in pages] == ["host_down"]
    assert notifications == []
    stored = await db_module.list_topology_entity_behind("cato", 65)
    assert stored[("device", "d:5004")]["hosts"] == [socket]


async def test_cato_disconnect_event_for_a_down_polled_socket_adds_no_alert(notifications, sweep, monkeypatch):
    """The events feed reports the site disconnected before any collection
    has seen it down: the Socket's host is already reported down, so its
    host_down alert stays the only alert and the only notification."""
    await db_module.init_db()
    pages: list[dict] = []

    async def _page(alert: dict) -> None:
        pages.append(alert)

    monkeypatch.setattr("routes.db.monitoring._alert_created_hook", _page)
    org = await db_module.create_meraki_org(
        "Example Cato", provider="cato", org_id=cato_sample.EVENTS_ACCOUNT_ID, api_key="k"
    )
    group = await db_module.create_group("root-cause-cato-feed")
    socket = await db_module.add_host(
        group, "denver-socket", "192.0.2.34", device_type="cato_socket", address_confirmed=True
    )
    await _poll(socket, "ok")
    up = SNAPSHOTS["cato"]()
    next(n for n in up["nodes"] if n["id"] == "d:5004")["inventory"] = {"host_id": socket}
    up = _set_status(up, "online", "d:5004")
    next(s for s in up["sites"] if s["id"] == "1003")["status"] = "online"
    for edge in up["edges"]:
        if edge["a"] == "d:5004":
            edge["status"] = "reachable"
    # The only collection: everything of Branch-Denver is up in it.
    await tracking.record_snapshot_states("cato", org["id"], up, now=T0)

    await _fail(socket)
    await monitoring._evaluate_host_reachability([])
    page = events_feed.parse_page(cato_sample.feed_page([cato_sample.site_disconnected()]))
    events = events_feed.classify(page["records"], org_ref=org["id"], org_name="Example Cato")["alerts"]
    result = await vendor_alerts.ingest("cato", events)

    # Stored and listed against the host, with no alert of its own.
    assert result["new"] == 1 and result["alerted"] == 1
    (row,) = await db_module.list_vendor_alerts(provider="cato")
    assert row["alert_via"] == vendor_alerts.VIA_HOST_DOWN and row["host_id"] == socket
    alerts = await db_module.get_monitoring_alerts(host_id=socket, acknowledged=False)
    assert [a["metric"] for a in alerts] == ["host_down"]
    assert not [a for a in await db_module.get_monitoring_alerts() if a["alert_type"] == vendor_alerts.ALERT_TYPE]
    assert [p["metric"] for p in pages] == ["host_down"]
    assert notifications == []

    # The same event read again changes nothing.
    again = await vendor_alerts.ingest("cato", events)
    assert again["alerted"] == 0 and [p["metric"] for p in pages] == ["host_down"]


async def _entity_alert(host_id: int) -> str:
    alerts = await db_module.get_monitoring_alerts(host_id=host_id, acknowledged=False)
    found = [a["message"] for a in alerts if a["alert_type"] == tracking.ALERT_TYPE]
    assert len(found) == 1, found
    return found[0]


async def test_entity_alert_names_only_what_is_in_its_hosts_group(notifications):
    """A root cause entity matched to a host of one group, with entities
    behind it matched to hosts of that group, of another group and of none:
    its alert (read by the users of the first group) names only the first."""
    await db_module.init_db()
    branch = await db_module.create_group("entity-scope-branch")
    hub = await db_module.create_group("entity-scope-hub")
    mx = await _host(branch, "scope-branch-mx", 71)
    sw_in = await _host(branch, "scope-branch-sw", 72)
    sw_out = await _host(hub, "scope-hub-sw", 73)
    matched = {"d:Q2MX-0001-0001": mx, "d:Q2SW-0001-0001": sw_in, "d:Q2SW-0001-0002": sw_out}
    base = SNAPSHOTS["meraki"]()
    for node in base["nodes"]:
        if node["id"] in matched:
            node["inventory"] = {"host_id": matched[node["id"]]}
    names = {e["entity_id"]: e["name"] for e in _entities("meraki", base)}
    await tracking.record_snapshot_states("meraki", 64, base, now=T0)
    await tracking.record_snapshot_states("meraki", 64, _set_status(base, "offline", *_BRANCH), now=T1)

    message = await _entity_alert(mx)
    # Everything behind it is in the count; only the switch of its group is
    # named, the rest are counted.
    found = re.search(r"; (\d+) behind it are unreachable: (.*), (\d+) others outside this group$", message)
    assert found, message
    assert int(found[1]) >= len(_BRANCH) - 1
    assert found[2] == names["d:Q2SW-0001-0001"] and int(found[3]) == int(found[1]) - 1
    for entity_id in _BRANCH[2:]:
        assert names[entity_id] not in message, entity_id

    # The appliance answers again; both switches stay down and alert on
    # their own: the one of the other group does not name the appliance.
    await tracking.record_snapshot_states(
        "meraki", 64, _set_status(base, "offline", "d:Q2SW-0001-0001", "d:Q2SW-0001-0002"), now=T2
    )
    inside = await _entity_alert(sw_in)
    assert f"was unreachable behind {names['d:Q2MX-0001-0001']}," in inside, inside
    outside = await _entity_alert(sw_out)
    assert "was unreachable behind 1 other outside this group," in outside, outside
    assert names["d:Q2MX-0001-0001"] not in outside


async def test_host_down_sweep_follows_manual_and_group_dependencies(sweep):
    await db_module.init_db()
    site = await db_module.create_group("root-cause-site")
    wan = await _host(await db_module.create_group("root-cause-core"), "wan-rtr-01", 40)
    fw = await _host(site, "site-fw-01", 41)
    srv = await _host(site, "site-srv-01", 42)
    lone = await _host(site, "site-lone-01", 43)
    for host_id in (wan, fw, srv, lone):
        await _poll(host_id, "ok")
    await db_module.set_group_dependencies(site, [wan])  # every host of the site
    await db_module.set_host_dependencies(srv, [fw])  # its own parent wins
    parents = await db_module.get_effective_host_parents()
    assert parents == {fw: {wan}, srv: {fw}, lone: {wan}}

    await _fail(wan, fw, srv, lone)
    await monitoring._evaluate_host_reachability([])
    alerts = await _open_host_alerts()
    # wan-rtr-01 has no link and no parent: the root cause of all three.
    assert alerts[wan]["metric"] == "host_down"
    assert alerts[wan]["message"].endswith("; 3 hosts behind it are unreachable: 3 hosts in other groups")
    assert {alerts[h]["metric"] for h in (fw, srv, lone)} == {"host_unreachable"}
    assert alerts[srv]["message"] == "Unreachable behind 1 host in another group (down)"

    # The firewall answers again: the server (behind it only) is its own root cause.
    await _poll(fw, "ok")
    await monitoring._evaluate_host_reachability([])
    alerts = await _open_host_alerts()
    assert alerts[srv]["metric"] == "host_down" and alerts[lone]["metric"] == "host_unreachable"


# ── API ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def api(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-root-cause")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    return client, {"X-CSRF-Token": resp.json().get("csrf_token", "")}


def _api_hosts(client, headers) -> tuple[int, dict[str, int]]:
    group = client.post("/api/inventory", json={"name": "deps-api", "description": ""}, headers=headers).json()["id"]
    ids = {}
    for n, name in enumerate(("rtr-a", "fw-b", "srv-c"), start=60):
        resp = client.post(
            f"/api/inventory/{group}/hosts",
            json={"hostname": name, "ip_address": f"198.51.100.{n}", "device_type": "cisco_ios"},
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        ids[name] = resp.json()["id"]
    return group, ids


def test_api_sets_and_validates_host_dependencies(api):
    client, headers = api
    group, ids = _api_hosts(client, headers)
    url = f"/api/hosts/{ids['fw-b']}/dependencies"
    assert client.get(url).json()["parents"] == []

    resp = client.put(url, json={"parent_ids": [ids["rtr-a"]]}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [p["hostname"] for p in body["parents"]] == ["rtr-a"] and body["effective"] == "host"
    dependants = client.get(f"/api/hosts/{ids['rtr-a']}/dependencies").json()["dependants"]
    assert [d["hostname"] for d in dependants] == ["fw-b"]

    # Itself, a cycle: 400; an unknown host: 404.
    assert client.put(url, json={"parent_ids": [ids["fw-b"]]}, headers=headers).status_code == 400
    assert client.put(url, json={"parent_ids": [999999]}, headers=headers).status_code == 404
    back = client.put(f"/api/hosts/{ids['rtr-a']}/dependencies", json={"parent_ids": [ids["fw-b"]]}, headers=headers)
    assert back.status_code == 400 and "cycle" in back.text
    too_many = client.put(url, json={"parent_ids": list(range(1, 30))}, headers=headers)
    assert too_many.status_code == 422

    # Group level: every host of the group without its own parents.
    resp = client.put(f"/api/inventory/{group}/dependencies", json={"parent_ids": [ids["rtr-a"]]}, headers=headers)
    assert resp.status_code == 200 and [p["id"] for p in resp.json()["parents"]] == [ids["rtr-a"]]
    srv = client.get(f"/api/hosts/{ids['srv-c']}/dependencies").json()
    assert srv["effective"] == "group" and [p["hostname"] for p in srv["group_parents"]] == ["rtr-a"]
    # A group parent that would close a cycle: fw-b depends on rtr-a, and
    # rtr-a (no parents of its own) would take the group's fw-b.
    cycle = client.put(f"/api/inventory/{group}/dependencies", json={"parent_ids": [ids["fw-b"]]}, headers=headers)
    assert cycle.status_code == 400 and "cycle" in cycle.text
    unknown = client.put(f"/api/inventory/{group}/dependencies", json={"parent_ids": [999999]}, headers=headers)
    assert unknown.status_code == 404
    client.put(f"/api/inventory/{group}/dependencies", json={"parent_ids": []}, headers=headers)
    assert client.put(url, json={"parent_ids": []}, headers=headers).json()["effective"] == ""
    assert client.get("/api/hosts/999999/dependencies").status_code == 404


def _scoped_world(monkeypatch, request):
    """An admin, a user limited to (and writing) group "deps-branch", two
    hosts there and one in "deps-hub" that the user cannot read."""
    admin = admin_client(monkeypatch, request)
    ids = {}
    for group_name, hosts in (("deps-branch", ("branch-gw", "branch-sw")), ("deps-hub", ("hub-core",))):
        group = admin.post("/api/inventory", json={"name": group_name, "description": ""}).json()["id"]
        ids[group_name] = group
        for n, name in enumerate(hosts, start=len(ids) * 10):
            resp = admin.post(
                f"/api/inventory/{group}/hosts",
                json={"hostname": name, "ip_address": f"203.0.113.{n}", "device_type": "cisco_ios"},
            )
            assert resp.status_code == 201, resp.text
            ids[name] = resp.json()["id"]
    user = user_client(
        admin, "branch-operator", features=["inventory", "inventory.write"], write_groups=[ids["deps-branch"]]
    )
    assert user.get(f"/api/hosts/{ids['hub-core']}/dependencies").status_code == 404
    return admin, user, ids


@pytest.mark.parametrize("level", ["host", "group"])
def test_api_unknown_and_unreadable_parents_get_the_same_answer(monkeypatch, request, level):
    admin, user, ids = _scoped_world(monkeypatch, request)
    url = f"/api/hosts/{ids['branch-sw']}/dependencies"
    if level == "group":
        url = f"/api/inventory/{ids['deps-branch']}/dependencies"
    unknown = user.put(url, json={"parent_ids": [999999]})
    hidden = user.put(url, json={"parent_ids": [ids["hub-core"]]})
    assert (unknown.status_code, unknown.json()) == (hidden.status_code, hidden.json())
    assert unknown.status_code == 404 and "A parent host does not exist" in unknown.text
    # An unrestricted caller gets the same answer for an unknown id.
    assert admin.put(url, json={"parent_ids": [999999]}).status_code == 404


def test_api_cycle_refusal_does_not_name_a_host_outside_the_callers_groups(monkeypatch, request):
    admin, user, ids = _scoped_world(monkeypatch, request)
    gw, sw, hub = ids["branch-gw"], ids["branch-sw"], ids["hub-core"]
    assert admin.put(f"/api/hosts/{gw}/dependencies", json={"parent_ids": [hub]}).status_code == 200
    assert admin.put(f"/api/hosts/{hub}/dependencies", json={"parent_ids": [sw]}).status_code == 200
    # sw -> gw -> hub -> sw: refused, the hub host is not named.
    resp = user.put(f"/api/hosts/{sw}/dependencies", json={"parent_ids": [gw]})
    assert resp.status_code == 400, resp.text
    assert "cycle" in resp.text and "hub-core" not in resp.text
    assert "a host outside your groups" in resp.text and "branch-gw" in resp.text
    # An admin sees every name.
    resp = admin.put(f"/api/hosts/{sw}/dependencies", json={"parent_ids": [gw]})
    assert resp.status_code == 400 and "hub-core" in resp.text


# ── Correlation with the neighbors' alerts ───────────────────────────────────


def test_neighbor_alert_subjects_are_read_from_message_key_and_interfaces():
    bgp = {
        "metric": "bgp_peer_down",
        "message": "BGP peer 192.0.2.1 (AS 64500) is idle",
        "dedup_key": "3:bgp_peer_down:192.0.2.1",
    }
    assert neighbor_alerts.alert_addresses(bgp) == ["192.0.2.1"]
    ospf = {
        "metric": "ospf_neighbor_down",
        "message": "OSPF neighbor is down",
        "dedup_key": "3:ospf_neighbor_down:192.0.2.9.0",
    }
    assert neighbor_alerts.alert_addresses(ospf) == ["192.0.2.9"]
    assert neighbor_alerts.alert_addresses({"metric": "cpu", "message": "192.0.2.1"}) == []
    count = {"metric": "interface_down", "message": "2 interface(s) down: GigabitEthernet0/1, Gi0/2", "dedup_key": ""}
    assert neighbor_alerts.alert_interfaces(count) == ["gi0/1", "gi0/2"]
    critical = {"metric": "interface_critical_down", "dedup_key": "3:interface_critical_down:Te1/0/1"}
    assert neighbor_alerts.alert_interfaces(critical) == ["te1/0/1"]
    links = [
        {"source_host_id": 3, "source_interface": "Gi0/1", "target_host_id": 4, "target_interface": "Gi1"},
        {"source_host_id": 5, "source_interface": "Gi9", "target_host_id": 3, "target_interface": "Gi0/2"},
    ]
    assert neighbor_alerts.linked_hosts(3, ["gi0/1", "gi0/2"], links) == {4, 5}


async def test_correlation_ties_neighbor_alerts_to_the_dead_device(sweep):
    await db_module.init_db()
    group = await db_module.create_group("root-cause-corr")
    dead = await _host(group, "core-a", 51)
    peer = await _host(group, "edge-b", 52)
    switch = await _host(group, "acc-c", 53)
    for host_id in (dead, peer, switch):
        await _poll(host_id, "ok")
    await db_module.upsert_topology_link(switch, "192.0.2.51", "Gi0/1", dead, "", "core-a", "Gi1/0/1", "cdp")
    await _fail(dead)
    await monitoring._evaluate_host_reachability([])
    down_alert = (await _open_host_alerts())[dead]
    bgp_id = await db_module.create_monitoring_alert(
        host_id=peer,
        poll_id=None,
        alert_type="threshold",
        metric="bgp_peer_down",
        message="BGP peer 192.0.2.51 (AS 64500) is idle",
        severity="critical",
        dedup_key=f"{peer}:bgp_peer_down:192.0.2.51",
        notify=False,
    )
    if_id = await db_module.create_monitoring_alert(
        host_id=switch,
        poll_id=None,
        alert_type="status",
        metric="interface_down",
        message="1 interface(s) down: GigabitEthernet0/1",
        severity="warning",
        notify=False,
    )
    bgp = await db_module.get_monitoring_alert(bgp_id)
    related = await neighbor_alerts.correlate(bgp, None)
    assert [a["id"] for a in related["down_host_alerts"]] == [down_alert["id"]]
    # Each row names its device, so the dialog links it by name.
    assert [a["hostname"] for a in related["down_host_alerts"]] == ["core-a"]
    related = await neighbor_alerts.correlate(await db_module.get_monitoring_alert(down_alert["id"]), None)
    assert sorted(a["id"] for a in related["neighbor_alerts"]) == sorted([bgp_id, if_id])
    assert sorted(a["hostname"] for a in related["neighbor_alerts"]) == ["acc-c", "edge-b"]
    # A caller who may not read the neighbors' hosts does not get their alerts.
    related = await neighbor_alerts.correlate(await db_module.get_monitoring_alert(down_alert["id"]), frozenset({dead}))
    assert related["neighbor_alerts"] == []
