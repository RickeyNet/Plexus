"""Design checks through the API: what each kind accepts, the devices a
selection covers before and after it is saved, changing, copying, switching
off and deleting a check, exceptions with a reason and an end date, who may
do what, and runs: the schedule, two servers on one database, a server that
stops partway, a device that stops answering, the history and its
retention. Every name and address is invented."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol import (
    design_checks as dc,
    design_redundancy as dn,
    design_routing as dr,
    design_traffic as dt,
    object_scope,
)
from netcontrol.routes import design_checks as dcr, monitoring, route_capture
from routes.db import monitoring as db_monitoring

from mcp_helpers import CsrfClient, admin_client, user_client
from pg_raw import execute as pg_execute, fetch as pg_fetch, fetchval as pg_fetchval

API = "/api/monitoring/design-checks"
ALL = {"all": True}


# ── What each kind accepts ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "sent", "stored"),
    [
        ("link_speed_duplex", {}, {"one_end": False}),
        ("link_mtu", {}, {"one_end": False}),
        ("link_vlans", {"require_defined": True}, {"one_end": False, "require_defined": True}),
        ("link_native_vlan", {"one_end": True}, {"one_end": True}),
        ("link_subnet", {"one_end": True}, {"one_end": True}),
        ("link_ospf", {"same_cost": True}, {"one_end": False, "same_cost": True}),
        ("link_port_channel", None, {"one_end": False}),
        ("gateway_group", {"at_least_two": True}, {"at_least_two": True}),
        ("bgp_session", {}, {}),
        (
            "same_value",
            {"value": "software_version", "split_by": "site"},
            {"split_by": "site", "value": "software_version"},
        ),
        (
            "same_value",
            {"value": "config", "pattern": r" ^ntp server (\S+) "},
            {"split_by": "", "value": "config", "pattern": r"^ntp server (\S+)"},
        ),
        ("root_in_set", {"vlans": [20, 10, 10]}, {"split_by": "", "vlans": [10, 20]}),
        ("root_in_set", {}, {"split_by": "", "vlans": []}),
        ("linked_to", {}, {"min_links": 2}),
        ("linked_to", {"min_links": 3}, {"min_links": 3}),
        ("routing_neighbors", {}, {"protocol": "ospf", "min_neighbors": 0}),
        ("routing_neighbors", {"protocol": "bgp", "min_neighbors": 2}, {"protocol": "bgp", "min_neighbors": 2}),
        ("unique_router_id", {"protocol": "bgp"}, {"protocol": "bgp"}),
        ("ospf_area", {}, {}),
        ("route_path", {"network": "Default"}, {"network": "0.0.0.0/0", "backup_via": None}),
        (
            "route_path",
            {"network": "203.0.113.7/24", "backup_via": {"all": True}},
            {"network": "203.0.113.0/24", "backup_via": {"all": True}},
        ),
        ("default_route", {}, {"learned": ""}),
        ("default_route", {"learned": "bgp"}, {"learned": "bgp"}),
        ("gateway_active", {}, {}),
        ("pair_health", {}, {}),
        ("pair_alike", {}, {"compare": ["gateways", "vlans"]}),
        ("pair_alike", {"compare": ["model", "version", "model"]}, {"compare": ["version", "model"]}),
    ],
)
def test_the_settings_of_each_kind(kind, sent, stored):
    assert dc.clean_params(kind, sent) == stored
    # What was stored is accepted again as it is.
    assert dc.clean_params(kind, stored) == stored


@pytest.mark.parametrize(
    ("kind", "sent", "says"),
    [
        ("link_duplex", {}, "Unknown kind"),
        ("link_mtu", {"mtu": 9000}, "not a setting"),
        ("link_native_vlan", {"native_vlan": 1}, "not a setting"),
        ("link_speed_duplex", {"one_end": "yes"}, "true or false"),
        ("link_speed_duplex", {"same_cost": True}, "not a setting"),
        ("link_vlans", {"native_vlan": 1}, "not a setting"),
        ("link_subnet", {"prefix": "192.0.2.0/30"}, "not a setting"),
        ("link_ospf", {"cost": 10}, "not a setting"),
        ("link_port_channel", {"members": 2}, "not a setting"),
        ("gateway_group", {"active": "dist-01"}, "not a setting"),
        ("gateway_group", {"at_least_two": 2}, "true or false"),
        ("bgp_session", {"remote_as": 64512}, "not a setting"),
        ("bgp_session", [], "object of settings"),
        ("same_value", {}, "Choose what"),
        ("same_value", {"value": "hostname"}, "Choose what"),
        ("same_value", {"value": "model", "split_by": "rack"}, "Split by"),
        ("same_value", {"value": "model", "pattern": "x(y)"}, "Only a value taken"),
        ("same_value", {"value": "config"}, "one capture group"),
        ("same_value", {"value": "config", "pattern": "^ntp server"}, "one capture group"),
        ("same_value", {"value": "config", "pattern": r"^(ntp) server (\S+)"}, "one capture group"),
        ("same_value", {"value": "config", "pattern": r"^ntp server (?=x)(\S+)"}, "Not a supported"),
        ("same_value", {"value": "config", "pattern": "(" + "a" * 600 + ")"}, "At most"),
        # No expected value for one device: that is another feature's question.
        ("same_value", {"value": "software_version", "expected": "17.9.4"}, "not a setting"),
        ("root_in_set", {"vlans": [0]}, "1 to 4094"),
        ("root_in_set", {"vlans": [4095]}, "1 to 4094"),
        ("root_in_set", {"vlans": "10,20"}, "list"),
        ("root_in_set", {"root": "dist-01"}, "not a setting"),
        ("linked_to", {"min_links": 0}, "1 to 16"),
        ("linked_to", {"min_links": 17}, "1 to 16"),
        ("linked_to", {"min_links": True}, "1 to 16"),
        ("linked_to", {"min_links": "2"}, "1 to 16"),
        ("routing_neighbors", {"protocol": "eigrp"}, "ospf or bgp"),
        ("routing_neighbors", {"min_neighbors": 17}, "0 to 16"),
        ("routing_neighbors", {"neighbor": "192.0.2.1"}, "not a setting"),
        ("unique_router_id", {"protocol": ""}, "ospf or bgp"),
        ("ospf_area", {"area": 0}, "not a setting"),
        ("route_path", {}, "Type the network"),
        ("route_path", {"network": "core-01"}, "Type the network"),
        ("route_path", {"network": "default", "backup_via": {}}, "backup_via: Choose the devices"),
        ("route_path", {"network": "default", "next_hop": "192.0.2.1"}, "not a setting"),
        ("default_route", {"learned": "rip"}, "static, ospf or bgp"),
        # Which device is active is said by choosing devices, never by a name in the settings.
        ("gateway_active", {"active": "dist-01"}, "not a setting"),
        ("pair_health", {"partner": "fw-02"}, "not a setting"),
        ("pair_alike", {"compare": []}, "compared on"),
        ("pair_alike", {"compare": ["hostname"]}, "compared on"),
        ("pair_alike", {"compare": "vlans"}, "compared on"),
    ],
)
def test_what_each_kind_refuses(kind, sent, says):
    with pytest.raises(ValueError, match=says):
        dc.clean_params(kind, sent)


def test_every_kind_is_covered_by_the_two_tables_above():
    groups = (dc.LINK_KINDS, dc.SHARED_KINDS, dc.SET_KINDS, dc.ROUTING_KINDS, dc.REDUNDANCY_KINDS, dc.TRAFFIC_KINDS)
    assert set(dc.KINDS) == {kind for group in groups for kind in group} and len(dc.KINDS) == 22
    assert set(dc.SECOND_SELECTION) == {
        "linked_to",
        "root_in_set",
        "routing_neighbors",
        "route_path",
        "gateway_active",
        *dc.TRAFFIC_KINDS,
    }
    # The kinds judged by path trace have their settings covered in tests/test_design_traffic.py.
    assert set(dt.KINDS) == set(dc.TRAFFIC_KINDS)
    # Every kind the redundancy module judges can be chosen, and the other way round.
    assert set(dn.KINDS) == {*dc.REDUNDANCY_KINDS, "root_in_set", "linked_to"}
    # Every kind the routing module judges can be chosen, and the other way round.
    assert set(dr.KINDS) == {*dc.ROUTING_KINDS, "bgp_session"}
    needed = {"same_value": {"value": "model"}, "route_path": {"network": "default"}}
    for kind in dc.KINDS:
        if kind in dc.NOT_COLLECTED:
            continue
        assert dc.clean_params(kind, needed.get(kind, {})) is not None


def test_the_forms_of_a_selection():
    assert dc.selection_form(ALL) == dc.ALL
    assert dc.selection_form({"dynamic_group_id": 4}) == dc.DYNAMIC_GROUP
    assert dc.selection_form({"groups": [1], "tag_ids": [2]}) == dc.FILTER
    for bad in ({}, None, [], {"all": False}, {"all": True, "groups": [1]}, {"dynamic_group_id": 0}):
        with pytest.raises(ValueError):
            dc.selection_form(bad)
    with pytest.raises(ValueError):
        dc.selection_form({"dynamic_group_id": 4, "platforms": ["cisco_xe"]})
    one = {"search": {"mode": "regex", "value": r"^core-01\.example\.com$"}}
    assert dc.names_one_device(one)
    assert not dc.names_one_device({"search": {"mode": "regex", "value": "^core-0.$"}})
    assert not dc.names_one_device({"search": {"mode": "contains", "value": "core-01"}})
    assert not dc.names_one_device({"groups": [1]})


# ── The API ──────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _tree(admin: CsrfClient) -> dict[str, int]:
    """Two inventory groups: ``a`` with two switches, ``b`` with a firewall.
    They are the only devices: startup seeds a demo inventory, and these
    tests count what a selection of every device covers."""
    asyncio.run(pg_execute("DELETE FROM hosts"))
    t: dict[str, int] = {}
    for key, name in (("a", "dc-site-a"), ("b", "dc-site-b")):
        made = admin.post("/api/inventory", json={"name": name})
        assert made.status_code == 201, made.text
        t[key] = int(made.json()["id"])
    for key, group, name, address, device_type in (
        ("a1", "a", "dist-01.example.com", "192.0.2.11", "cisco_xe"),
        ("a2", "a", "dist-02.example.com", "192.0.2.12", "cisco_xe"),
        ("b1", "b", "edge-fw1.example.com", "198.51.100.11", "fortinet"),
    ):
        body = {"hostname": name, "ip_address": address, "device_type": device_type}
        made = admin.post(f"/api/inventory/{t[group]}/hosts", json=body)
        assert made.status_code == 201, made.text
        t[key] = int(made.json()["id"])
    return t


def _body(**fields) -> dict:
    return {"name": "Same speed on both ends", "kind": "link_speed_duplex", "selection": ALL, **fields}


def _make(admin: CsrfClient, **fields) -> dict:
    made = admin.post(API, json=_body(**fields))
    assert made.status_code == 201, made.text
    return made.json()


def _ids(listing: dict) -> set[int]:
    return {int(host["id"]) for host in listing["hosts"]}


def _ahead(days: float) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _grant(admin: CsrfClient, check_id: int, **fields) -> dict:
    body = {"subject_key": "link:1:2", "difference_key": "speed", "reason": "Old optic", "ends_at": _ahead(30)}
    made = admin.post(f"{API}/{check_id}/exceptions", json={**body, **fields})
    assert made.status_code == 201, made.text
    return made.json()


async def _result(check_id: int, subject: str, host_ids: list[int], result: str = "fail") -> None:
    """A stored result, as a run of the check would leave it."""
    await pg_execute(
        """INSERT INTO design_check_results
               (check_id, subject_key, subject_kind, host_ids_json, result, checked_at, status_since)
           VALUES ($1, $2, 'link', $3, $4, now(), now())""",
        check_id,
        subject,
        str(host_ids),
        result,
    )


async def _results(check_id: int) -> int:
    return int(await pg_fetchval("SELECT COUNT(*) FROM design_check_results WHERE check_id = $1", check_id))


def test_create_read_change_copy_switch_off_and_delete(admin):
    t = _tree(admin)
    made = _make(admin, name="  Same   speed ", selection={"groups": [t["a"]]}, severity="critical")
    path = f"{API}/{made['id']}"
    assert made["name"] == "Same speed" and made["params"] == {"one_end": False} and made["revision"] == 1
    assert made["enabled"] and made["interval_minutes"] == 60 and made["max_age_hours"] == 48
    assert made["device_count"] == 2 and made["second_device_count"] is None and made["warnings"] == []
    assert made["alert_metric"] == f"design_check_{made['id']}" and made["created_by"] == "admin"
    assert admin.get(path).json()["selection"]["groups"] == [t["a"]]
    assert [c["id"] for c in admin.get(API).json()] == [made["id"]]

    # Name, severity and schedule keep the results; every change counts the revision.
    asyncio.run(_result(made["id"], "link:1:2", [t["a1"], t["a2"]]))
    renamed = admin.put(path, json={"revision": 1, "name": "Speed", "severity": "info", "interval_minutes": 0})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Speed" and renamed.json()["revision"] == 2
    assert renamed.json()["kind"] == "link_speed_duplex" and asyncio.run(_results(made["id"])) == 1

    # A copy is a check of its own, switched off, with no results or exceptions.
    _grant(admin, made["id"])
    copy = admin.post(f"{path}/copy")
    assert copy.status_code == 201, copy.text
    copied = copy.json()
    assert copied["id"] != made["id"] and copied["name"] == "Copy of Speed" and not copied["enabled"]
    for same in ("kind", "params", "selection", "severity", "interval_minutes", "max_age_hours"):
        assert copied[same] == renamed.json()[same]
    assert copied["revision"] == 1 and admin.get(f"{API}/{copied['id']}/exceptions").json() == []
    named = admin.post(f"{path}/copy", json={"name": "Speed, site B"})
    assert named.status_code == 201 and named.json()["name"] == "Speed, site B"
    assert admin.post(f"{API}/987654/copy").status_code == 404

    # Switched off: the results go, the check and its exception stay.
    off = admin.put(path, json={"revision": 2, "enabled": False})
    assert off.status_code == 200 and not off.json()["enabled"] and off.json()["exceptions_ended"] == 0
    assert asyncio.run(_results(made["id"])) == 0
    assert [e["holds"] for e in admin.get(f"{path}/exceptions").json()] == [True]

    assert admin.delete(path).json() == {"ok": True, "alerts_resolved": 0}
    assert admin.get(path).status_code == 404 and admin.delete(path).status_code == 404
    assert admin.put(path, json={"revision": 3, "name": "x"}).status_code == 404
    assert admin.get(f"{path}/exceptions").status_code == 404
    assert asyncio.run(pg_fetchval("SELECT COUNT(*) FROM design_check_exceptions")) == 0
    assert {c["id"] for c in admin.get(API).json()} == {copied["id"], named.json()["id"]}


def test_the_devices_a_check_covers_are_shown_before_and_after_saving(admin):
    t = _tree(admin)
    # Before: the preview resolves the selection and stores nothing.
    seen = admin.post(f"{API}/preview", json={"kind": "link_vlans", "selection": {"groups": [t["a"]]}})
    assert seen.status_code == 200, seen.text
    preview = seen.json()
    assert preview["devices"]["count"] == 2 and _ids(preview["devices"]) == {t["a1"], t["a2"]}
    assert preview["params"] == {"one_end": False, "require_defined": False} and preview["warnings"] == []
    assert preview["second_devices"] is None
    assert {"hostname", "ip_address", "group_name"} <= set(preview["devices"]["hosts"][0])
    assert admin.get(API).json() == []

    for selection, covered in (
        (ALL, {t["a1"], t["a2"], t["b1"]}),
        ({"platforms": ["fortinet"]}, {t["b1"]}),
        ({"groups": [t["a"], t["b"]], "platforms": ["cisco_xe"]}, {t["a1"], t["a2"]}),
    ):
        seen = admin.post(f"{API}/preview", json={"kind": "bgp_session", "selection": selection}).json()
        assert _ids(seen["devices"]) == covered, selection
    # One device has nothing to be compared with: a warning, not a refusal.
    lone = {"kind": "gateway_group", "selection": {"platforms": ["fortinet"]}}
    assert "fewer than two" in admin.post(f"{API}/preview", json=lone).json()["warnings"][0]
    saved = _make(admin, **lone)
    assert saved["device_count"] == 1 and "fewer than two" in saved["warnings"][0]

    # Two selections: the devices checked and the devices they must link to.
    uplinks = {"kind": "linked_to", "params": {"min_links": 2}, "selection": {"groups": [t["b"]]}}
    assert "second_selection" in admin.post(f"{API}/preview", json=uplinks).text
    uplinks["second_selection"] = {"groups": [t["a"]]}
    seen = admin.post(f"{API}/preview", json=uplinks).json()
    assert _ids(seen["devices"]) == {t["b1"]} and _ids(seen["second_devices"]) == {t["a1"], t["a2"]}
    assert seen["warnings"] == []
    check = _make(admin, name="Two uplinks", **uplinks)
    assert check["device_count"] == 1 and check["second_device_count"] == 2
    devices = admin.get(f"{API}/{check['id']}/devices").json()
    assert _ids(devices["devices"]) == {t["b1"]} and _ids(devices["second_devices"]) == {t["a1"], t["a2"]}

    # After: the selection is resolved at every read, so it follows the inventory.
    body = {"hostname": "edge-fw2.example.com", "ip_address": "198.51.100.12", "device_type": "fortinet"}
    added = int(admin.post(f"/api/inventory/{t['b']}/hosts", json=body).json()["id"])
    assert _ids(admin.get(f"{API}/{check['id']}/devices").json()["devices"]) == {t["b1"], added}
    assert admin.get(f"{API}/{check['id']}").json()["device_count"] == 2

    # Another selection is a change like any other, applied at the next run.
    asyncio.run(_result(check["id"], "device:1", [t["b1"]]))
    moved = admin.put(f"{API}/{check['id']}", json={"revision": 1, "selection": {"platforms": ["cisco_xe"]}})
    assert moved.status_code == 200 and moved.json()["device_count"] == 2
    assert asyncio.run(_results(check["id"])) == 1
    assert asyncio.run(pg_fetchval("SELECT last_run_at FROM design_checks WHERE id = $1", check["id"])) is None


def test_a_saved_dynamic_group_is_followed_and_a_deleted_one_covers_nothing(admin):
    t = _tree(admin)
    group = admin.post("/api/dynamic-groups", json={"name": "dc-firewalls", "filter": {"platforms": ["fortinet"]}})
    assert group.status_code == 201, group.text
    group_id = group.json()["id"]
    check = _make(admin, kind="bgp_session", selection={"dynamic_group_id": group_id})
    path = f"{API}/{check['id']}"
    assert check["device_count"] == 1 and not check["selection_deleted"]
    # Editing the group changes what the check covers.
    assert admin.put(f"/api/dynamic-groups/{group_id}", json={"filter": {"platforms": ["cisco_xe"]}}).status_code == 200
    assert _ids(admin.get(f"{path}/devices").json()["devices"]) == {t["a1"], t["a2"]}

    # Deleting it never widens the check: no device, and it says so.
    assert admin.delete(f"/api/dynamic-groups/{group_id}").status_code == 200
    gone = admin.get(path).json()
    assert gone["selection_deleted"] and gone["device_count"] == 0
    devices = admin.get(f"{path}/devices").json()
    assert devices["selection_deleted"] and devices["devices"]["hosts"] == []
    # It can still be renamed or switched off, and a new selection repairs it.
    off = admin.put(path, json={"revision": 1, "enabled": False, "name": "Peers"})
    assert off.status_code == 200 and off.json()["selection_deleted"]
    assert admin.post(f"{path}/copy").status_code == 400
    again = admin.put(path, json={"revision": 2, "selection": ALL})
    assert again.status_code == 200 and not again.json()["selection_deleted"] and again.json()["device_count"] == 3

    # The same for an inventory group named in the criteria.
    empty = int(admin.post("/api/inventory", json={"name": "dc-empty"}).json()["id"])
    by_group = _make(admin, name="By group", selection={"groups": [empty]})
    assert by_group["device_count"] == 0 and "fewer than two" in by_group["warnings"][0]
    assert admin.delete(f"/api/inventory/{empty}").status_code == 200
    assert admin.get(f"{API}/{by_group['id']}").json()["selection_deleted"]
    assert admin.post(API, json=_body(selection={"dynamic_group_id": group_id})).status_code == 400


def test_what_is_refused(admin):
    t = _tree(admin)
    for fields, says in (
        ({"kind": "link_mtu", "params": {"mtu": 9000}}, "not a setting"),
        ({"kind": "link_everything"}, "Unknown kind"),
        ({"params": {"expected": "full"}}, "not a setting"),
        ({"kind": "same_value", "params": {"value": "config", "pattern": "^ntp server"}}, "one capture group"),
        ({"kind": "linked_to"}, "second_selection"),
        ({"second_selection": ALL}, "one selection"),
        ({"selection": {}}, "Choose the devices"),
        ({"selection": {"all": False}}, "all set to true"),
        ({"selection": {"include_subgroups": True}}, "selection"),
        ({"selection": {"groups": [987654]}}, "Unknown inventory group"),
        ({"selection": {"tag_ids": [987654]}}, "Unknown tag"),
        ({"selection": {"hosts": [t["a1"]]}}, "Unknown criterion"),
        ({"selection": {"dynamic_group_id": 987654}}, "No such dynamic group"),
        ({"selection": {"dynamic_group_id": 1, "groups": [t["a"]]}}, "nothing else"),
        ({"kind": "root_in_set", "second_selection": {"groups": [987654]}}, "second_selection"),
        ({"interval_minutes": 5}, "At least 15"),
        ({"name": "   "}, "name"),
    ):
        answer = admin.post(API, json=_body(**fields))
        assert answer.status_code == 400 and says in answer.text, (fields, answer.text)
    for fields in ({"severity": "loud"}, {"max_age_hours": 0}, {"max_age_hours": 721}, {"surprise": 1}, {"name": ""}):
        assert admin.post(API, json=_body(**fields)).status_code == 422, fields
    # A configuration value on one named device grades that device alone.
    servers = {"kind": "same_value", "params": {"value": "config", "pattern": r"^ntp server (\S+)"}}
    one = {"search": {"mode": "regex", "value": r"^dist-01\.example\.com$"}}
    lone = admin.post(API, json=_body(**servers, selection=one))
    assert lone.status_code == 400 and "single named device" in lone.text
    assert admin.post(API, json=_body(**servers, selection={"groups": [t["a"]]})).status_code == 201
    assert admin.post(API, json=_body(kind="same_value", params={"value": "model"}, selection=one)).status_code == 201
    assert len(admin.get(API).json()) == 2

    check = _make(admin)
    path = f"{API}/{check['id']}"
    for body, says in (
        ({"name": "No revision"}, "revision"),
        ({"revision": "1", "name": "x"}, "revision"),
        ({"revision": 1, "surprise": 1}, "surprise"),
        ({"revision": 1, "kind": "link_everything"}, "Unknown kind"),
        ({"revision": 1, "selection": {"groups": [987654]}}, "Unknown inventory group"),
        ({"revision": 1, "end_exceptions": "yes"}, "end_exceptions"),
    ):
        answer = admin.put(path, json=body)
        assert answer.status_code == 400 and says in answer.text, (body, answer.text)
    assert admin.get(path).json()["revision"] == 1


def test_two_users_changing_one_check(admin):
    _tree(admin)
    check = _make(admin)
    path = f"{API}/{check['id']}"
    assert admin.put(path, json={"revision": 1, "severity": "critical"}).status_code == 200
    # The second change was made from the check as it was: it sees the first.
    late = admin.put(path, json={"revision": 1, "name": "Mine"})
    assert late.status_code == 409
    present = late.json()["detail"]["check"]
    assert present["severity"] == "critical" and present["revision"] == 2 and present["name"] == check["name"]
    assert admin.put(path, json={"revision": 2, "name": "Mine"}).json()["severity"] == "critical"
    # The store decides too, should two changes pass the look together.
    fields = {**asyncio.run(db.get_design_check(check["id"])), "name": "Lost"}
    stale = asyncio.run(
        db.update_design_check(check["id"], fields, revision=2, reset="", user="admin", now=datetime.now(UTC))
    )
    assert stale is None and admin.get(path).json()["name"] == "Mine"


def test_changing_what_is_compared_ends_the_exceptions_once_confirmed(admin):
    t = _tree(admin)
    check = _make(admin)
    path = f"{API}/{check['id']}"
    asyncio.run(_result(check["id"], "link:1:2", [t["a1"], t["a2"]]))
    _grant(admin, check["id"])
    _grant(admin, check["id"], subject_key="link:2:3")
    # The selection, the name and the schedule keep them.
    kept = admin.put(path, json={"revision": 1, "selection": {"groups": [t["a"]]}, "interval_minutes": 30})
    assert kept.status_code == 200 and kept.json()["exceptions_ended"] == 0

    asked = admin.put(path, json={"revision": 2, "params": {"one_end": True}})
    assert asked.status_code == 409
    assert asked.json()["detail"]["exceptions"] == 2 and "This ends 2 exceptions" in asked.json()["detail"]["message"]
    still = admin.get(path).json()
    assert still["params"] == {"one_end": False} and still["revision"] == 2
    assert asyncio.run(_results(check["id"])) == 1
    assert all(e["holds"] for e in admin.get(f"{path}/exceptions").json())

    done = admin.put(path, json={"revision": 2, "params": {"one_end": True}, "end_exceptions": True})
    assert done.status_code == 200, done.text
    assert done.json()["exceptions_ended"] == 2 and done.json()["params"] == {"one_end": True}
    assert asyncio.run(_results(check["id"])) == 0
    ended = admin.get(f"{path}/exceptions").json()
    assert len(ended) == 2 and not any(e["holds"] for e in ended) and {e["ended_by"] for e in ended} == {"admin"}
    # With none left, another kind needs no confirmation.
    other = admin.put(path, json={"revision": 3, "kind": "link_subnet", "params": {}})
    assert other.status_code == 200 and other.json()["exceptions_ended"] == 0


def test_an_exception_needs_a_reason_and_an_end_date(admin):
    _tree(admin)
    check = _make(admin)
    path = f"{API}/{check['id']}/exceptions"
    whole = {"subject_key": "link:1:2", "difference_key": "speed", "reason": "Old optic", "ends_at": _ahead(30)}
    for missing in ("reason", "ends_at", "subject_key", "difference_key"):
        assert admin.post(path, json={k: v for k, v in whole.items() if k != missing}).status_code == 422, missing
    for fields, says in (
        ({"reason": "   "}, "Say why"),
        ({"ends_at": _ahead(-1)}, "must be ahead"),
        ({"ends_at": _ahead(366)}, "At most 365 days"),
        ({"subject_key": "  "}, "Name the subject"),
    ):
        answer = admin.post(path, json={**whole, **fields})
        assert answer.status_code == 400 and says in answer.text, (fields, answer.text)
    assert admin.post(path, json={**whole, "ends_at": None}).status_code == 422
    assert admin.get(path).json() == []
    assert admin.post(f"{API}/987654/exceptions", json=whole).status_code == 404

    granted = _grant(admin, check["id"], reason="  Old   optic ")
    assert granted["reason"] == "Old optic" and granted["granted_by"] == "admin" and granted["holds"]
    assert granted["ended_at"] is None and not granted["ends_soon"]
    assert _grant(admin, check["id"], difference_key="duplex", ends_at=_ahead(365))["holds"]
    assert _grant(admin, check["id"], subject_key="link:2:3", ends_at=_ahead(13))["ends_soon"]
    # The same subject and difference again: refused, showing the one that holds.
    twice = admin.post(path, json={**whole, "reason": "Again"})
    assert twice.status_code == 409 and twice.json()["detail"]["exception"]["id"] == granted["id"]
    assert len(admin.get(path).json()) == 3

    # The reason and the end date may change; the subject and difference may not.
    one = f"{path}/{granted['id']}"
    changed = admin.put(one, json={"reason": "Optic on order", "ends_at": _ahead(60)})
    assert changed.status_code == 200 and changed.json()["reason"] == "Optic on order"
    assert changed.json()["ends_at"] > granted["ends_at"] and changed.json()["subject_key"] == "link:1:2"
    assert admin.put(one, json={"reason": "Later"}).json()["ends_at"] == changed.json()["ends_at"]
    assert admin.put(one, json={"subject_key": "link:9:9"}).status_code == 422
    assert admin.put(one, json={"difference_key": "duplex"}).status_code == 422
    assert admin.put(one, json={}).status_code == 400
    assert admin.put(one, json={"ends_at": _ahead(400)}).status_code == 400
    assert admin.put(one, json={"reason": " "}).status_code == 400
    assert admin.put(f"{path}/987654", json={"reason": "x"}).status_code == 404
    other = _make(admin, name="Other")
    assert admin.put(f"{API}/{other['id']}/exceptions/{granted['id']}", json={"reason": "x"}).status_code == 404

    # Every grant and change is in the audit log, with the old and new values.
    events = [(e["action"], e["detail"]) for e in asyncio.run(db.get_audit_events(50, "monitoring"))]
    grants = [detail for action, detail in events if action == "design_check.exception_granted"]
    assert len(grants) == 3 and any("reason='Old optic'" in detail and "ends_at=" in detail for detail in grants)
    changes = [detail for action, detail in events if action == "design_check.exception_changed"]
    assert len(changes) == 2 and any("'Old optic' -> 'Optic on order'" in detail for detail in changes)


def test_an_exception_that_ends(admin):
    _tree(admin)
    check = _make(admin)
    path = f"{API}/{check['id']}/exceptions"
    early = _grant(admin, check["id"])
    runs_out = _grant(admin, check["id"], subject_key="link:2:3")

    # Ended early by its holder: kept as the record, and it holds no more.
    ended = admin.delete(f"{path}/{early['id']}")
    assert ended.status_code == 200, ended.text
    assert not ended.json()["holds"] and ended.json()["ended_by"] == "admin" and ended.json()["ended_at"]
    assert admin.delete(f"{path}/{early['id']}").status_code == 409
    assert admin.put(f"{path}/{early['id']}", json={"reason": "Back"}).status_code == 409
    log = [(e["action"], e["detail"]) for e in asyncio.run(db.get_audit_events(50, "monitoring"))]
    assert [d for a, d in log if a == "design_check.exception_ended" and "subject='link:1:2'" in d]

    # The end date passes: it holds no more, with nobody having ended it.
    asyncio.run(
        pg_execute(
            "UPDATE design_check_exceptions SET ends_at = now() - interval '1 minute' WHERE id = $1", runs_out["id"]
        )
    )
    listed = {e["id"]: e for e in admin.get(path).json()}
    over = listed[runs_out["id"]]
    assert (
        not over["holds"] and not over["ends_soon"] and over["ended_at"] == over["ends_at"] and over["ended_by"] == ""
    )
    assert admin.put(f"{path}/{runs_out['id']}", json={"ends_at": _ahead(30)}).status_code == 409
    assert admin.delete(f"{path}/{runs_out['id']}").status_code == 409
    now = datetime.now(UTC)
    assert asyncio.run(db.count_holding_design_check_exceptions(check["id"], now)) == 0
    assert asyncio.run(db.holding_design_check_exception(check["id"], "link:2:3", "speed", now)) is None
    # So a change of what is compared has nothing to confirm.
    assert admin.put(f"{API}/{check['id']}", json={"revision": 1, "params": {"one_end": True}}).status_code == 200

    # Both failures can be accepted again, each as a new exception.
    again = _grant(admin, check["id"], subject_key="link:2:3", reason="Still waiting")
    assert again["id"] != runs_out["id"] and again["holds"]
    assert _grant(admin, check["id"])["id"] != early["id"]
    listed = admin.get(path).json()
    assert [e["holds"] for e in listed] == [True, True, False, False]
    # Ended ones are kept for a year, then dropped.
    year = timedelta(days=365)
    assert asyncio.run(db.prune_design_check_exceptions(now - year)) == 0
    assert asyncio.run(db.prune_design_check_exceptions(now + timedelta(minutes=5))) == 2
    assert [e["holds"] for e in admin.get(path).json()] == [True, True]


def test_an_exception_on_a_check_deleted_meanwhile_is_not_stored(admin):
    _tree(admin)
    check = _make(admin)
    assert admin.delete(f"{API}/{check['id']}").status_code == 200
    now = datetime.now(UTC)
    stored = asyncio.run(
        db.create_design_check_exception(
            check["id"],
            subject_key="link:1:2",
            difference_key="speed",
            reason="Old optic",
            ends_at=now + timedelta(days=1),
            user="admin",
            now=now,
        )
    )
    assert stored is None and asyncio.run(pg_fetchval("SELECT COUNT(*) FROM design_check_exceptions")) == 0


def test_who_may_read_and_change(admin):
    t = _tree(admin)
    check = _make(admin)
    path = f"{API}/{check['id']}"
    exception = _grant(admin, check["id"])
    read, write = ["monitoring"], ["monitoring", "monitoring.write"]

    assert user_client(admin, "dc-none", features=["inventory"]).get(API).status_code == 403
    # Read only: everything can be read, nothing changed.
    reader = user_client(admin, "dc-reader", features=read)
    assert reader.get(API).json()[0]["device_count"] == 3
    assert reader.get(path).status_code == 200 and reader.get(f"{path}/devices").json()["devices"]["count"] == 3
    assert [e["id"] for e in reader.get(f"{path}/exceptions").json()] == [exception["id"]]
    whole = {"subject_key": "link:2:3", "difference_key": "speed", "reason": "No", "ends_at": _ahead(5)}
    for refused in (
        reader.post(API, json=_body()),
        reader.post(f"{API}/preview", json={"kind": "bgp_session", "selection": ALL}),
        reader.put(path, json={"revision": 1, "name": "Taken"}),
        reader.post(f"{path}/copy"),
        reader.delete(path),
        reader.post(f"{path}/exceptions", json=whole),
        reader.put(f"{path}/exceptions/{exception['id']}", json={"reason": "Taken"}),
        reader.delete(f"{path}/exceptions/{exception['id']}"),
    ):
        assert refused.status_code == 403
    # Modify on monitoring is enough: a design check sends nothing to a device.
    writer = user_client(admin, "dc-writer", features=write)
    assert writer.post(API, json=_body(name="Theirs")).status_code == 201
    assert writer.post(f"{API}/preview", json={"kind": "bgp_session", "selection": ALL}).status_code == 200
    assert writer.put(f"{path}/exceptions/{exception['id']}", json={"reason": "Checked"}).status_code == 200
    assert admin.get(path).json()["name"] == check["name"] and len(admin.get(API).json()) == 2
    assert t["a1"] in _ids(admin.get(f"{path}/devices").json()["devices"])


def test_a_user_limited_to_some_groups(admin):
    t = _tree(admin)
    check = _make(admin)
    path = f"{API}/{check['id']}"
    uplinks = _make(
        admin, name="Uplinks", kind="linked_to", selection={"groups": [t["b"]]}, second_selection={"groups": [t["a"]]}
    )
    # Three subjects: one all theirs, one with a hidden device, one never run.
    asyncio.run(_result(check["id"], "link:mine", [t["a1"], t["a2"]]))
    asyncio.run(_result(check["id"], "link:mixed", [t["a1"], t["b1"]]))
    mine = _grant(admin, check["id"], subject_key="link:mine")
    _grant(admin, check["id"], subject_key="link:mixed")
    _grant(admin, check["id"], subject_key="link:unseen")
    before = asyncio.run(db.get_design_check(check["id"]))

    limited = user_client(admin, "dc-limited", features=["monitoring", "monitoring.write"], write_groups=[t["a"]])
    # They see the checks, and of the devices only those they may read.
    listed = {c["id"]: c for c in limited.get(API).json()}
    assert set(listed) == {check["id"], uplinks["id"]}
    assert listed[check["id"]]["device_count"] == 2
    assert listed[uplinks["id"]]["device_count"] == 0 and listed[uplinks["id"]]["second_device_count"] == 2
    assert not listed[uplinks["id"]]["selection_deleted"]
    devices = limited.get(f"{path}/devices").json()["devices"]
    assert devices["count"] == 2 and _ids(devices) == {t["a1"], t["a2"]}
    assert "edge-fw1" not in limited.get(f"{path}/devices").text + limited.get(API).text
    assert limited.get(f"{API}/{uplinks['id']}/devices").json()["devices"]["hosts"] == []
    # An exception only when every device of its subject is theirs.
    assert [e["id"] for e in limited.get(f"{path}/exceptions").json()] == [mine["id"]]
    assert len(admin.get(f"{path}/exceptions").json()) == 3

    # A check covers devices by a filter, so none of it is theirs to change,
    # not even one whose devices are all in their groups.
    theirs = {"groups": [t["a"]]}
    whole = {"subject_key": "link:mine", "difference_key": "duplex", "reason": "No", "ends_at": _ahead(5)}
    for refused in (
        limited.post(API, json=_body(selection=theirs)),
        limited.post(f"{API}/preview", json={"kind": "bgp_session", "selection": theirs}),
        limited.put(path, json={"revision": 1, "name": "Taken"}),
        limited.put(path, json={"revision": 1, "enabled": False}),
        limited.post(f"{path}/copy"),
        limited.delete(path),
        limited.post(f"{path}/exceptions", json=whole),
        limited.put(f"{path}/exceptions/{mine['id']}", json={"reason": "Taken"}),
        limited.delete(f"{path}/exceptions/{mine['id']}"),
    ):
        assert refused.status_code == 403, refused.text
    assert asyncio.run(db.get_design_check(check["id"])) == before
    assert len(admin.get(API).json()) == 2 and asyncio.run(_results(check["id"])) == 2
    assert [e["reason"] for e in admin.get(f"{path}/exceptions").json() if e["id"] == mine["id"]] == ["Old optic"]

    # Read only on their groups: the same view.
    viewer = user_client(admin, "dc-viewer", features=["monitoring"], read_groups=[t["b"]])
    assert viewer.get(path).json()["device_count"] == 1
    assert viewer.get(f"{path}/exceptions").json() == []
    # A device that left the inventory hides its subject from them, never shows it.
    assert admin.delete(f"/api/hosts/{t['a2']}").status_code == 200
    assert limited.get(f"{path}/exceptions").json() == []


def test_router_is_scope_enforced():
    assert "netcontrol.routes.design_checks:router" in object_scope.SCOPE_ENFORCED_ROUTERS


# ── Running a check that compares link ends ──────────────────────────────────


async def _link(t: dict[str, int], far: str = "a2", speed: int = 1000) -> None:
    """A link from dist-01 Te1/0/1 to Te1/0/2 of ``far``, with both ports
    in their port tables: 10000 Mb/s on dist-01, ``speed`` on the far end."""
    await pg_execute(
        """INSERT INTO topology_links
               (source_host_id, source_ip, source_interface, target_host_id, target_device_name, target_interface)
           VALUES ($1, '192.0.2.11', 'TenGigabitEthernet1/0/1', $2, $3, 'Te1/0/2')""",
        t["a1"],
        t[far],
        f"far-end-{far}",
    )
    for host, name, mbps in ((t["a1"], "Te1/0/1", 10000), (t[far], "Te1/0/2", speed)):
        await pg_execute(
            """INSERT INTO interface_inventory (host_id, if_index, name, speed_mbps, duplex)
               VALUES ($1, -1, $2, $3, 'full') ON CONFLICT (host_id, if_index) DO NOTHING""",
            host,
            name,
            mbps,
        )


async def _far_speed(host_id: int, speed: int) -> None:
    await pg_execute("UPDATE interface_inventory SET speed_mbps = $2 WHERE host_id = $1", host_id, speed)


def _run(client: CsrfClient, check_id: int) -> dict:
    ran = client.post(f"{API}/{check_id}/run")
    assert ran.status_code == 200, ran.text
    return ran.json()


def test_running_a_link_check_stores_a_result_with_both_ends(admin):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)
    path = f"{API}/{check['id']}"
    # Never run: no result, and no last run.
    assert admin.get(f"{path}/results").json() == {
        "id": check["id"],
        "evaluated": True,
        "last_run_at": None,
        "counts": {"fail": 0, "not_read": 0, "excepted": 0, "pass": 0},
        "results": [],
    }

    [listed] = admin.get(API).json()
    assert listed["evaluated"] and listed["counts"] == {"fail": 0, "not_read": 0, "excepted": 0, "pass": 0}

    ran = _run(admin, check["id"])
    key = f"link:{t['a1']}:te1/0/1|{t['a2']}:te1/0/2"
    assert ran["counts"] == {"fail": 1, "not_read": 0, "excepted": 0, "pass": 0}
    # The list counts the results as the results do.
    assert admin.get(API).json()[0]["counts"] == ran["counts"]
    assert ran["warnings"] == [] and not ran["cut_short"] and ran["last_run_at"]
    [result] = ran["results"]
    assert (result["subject_key"], result["subject_kind"], result["result"]) == (key, "link", "fail")
    assert result["host_ids"] == [t["a1"], t["a2"]]
    assert result["summary"] == "Speed differs: 10000 and 1000 Mb/s" and result["difference_key"] == "speed:10000|1000"
    # Both devices, both ports and both values.
    near, far = result["ends"]
    assert (near["host_id"], near["device"], near["port"]) == (
        t["a1"],
        "dist-01.example.com",
        "TenGigabitEthernet1/0/1",
    )
    assert (far["host_id"], far["device"], far["port"]) == (t["a2"], "dist-02.example.com", "Te1/0/2")
    assert near["value"] == {"speed_mbps": 10000, "duplex": "full"} and far["value"] == {
        "speed_mbps": 1000,
        "duplex": "full",
    }
    assert near["read_at"] and far["read_at"] and near["reason"] == far["reason"] == ""
    # What was stored is what is read back.
    assert admin.get(f"{path}/results").json()["results"] == ran["results"]

    # The failure is accepted by an exception for exactly this difference.
    _grant(admin, check["id"], subject_key=key, difference_key="speed:10000|1000")
    excepted = _run(admin, check["id"])
    assert excepted["counts"] == {"fail": 0, "not_read": 0, "excepted": 1, "pass": 0}
    assert excepted["results"][0]["result"] == "excepted"
    # A wider difference is not what was accepted.
    asyncio.run(_far_speed(t["a2"], 100))
    assert _run(admin, check["id"])["results"][0]["result"] == "fail"

    # The far end could not be read: neither a pass nor a failure.
    asyncio.run(_far_speed(t["a2"], 0))
    unread = _run(admin, check["id"])
    assert unread["counts"] == {"fail": 0, "not_read": 1, "excepted": 0, "pass": 0}
    assert unread["results"][0]["summary"] == "dist-02.example.com: the speed of Te1/0/2 was not read"
    assert unread["results"][0]["ends"][1]["value"] == {"speed_mbps": None, "duplex": "full"}

    # Both ends agree. The result is since this run; a second run keeps that time.
    asyncio.run(_far_speed(t["a2"], 10000))
    passed = _run(admin, check["id"])
    assert passed["counts"] == {"fail": 0, "not_read": 0, "excepted": 0, "pass": 1}
    assert passed["results"][0]["summary"] == "Both ends read 10000 Mb/s, full duplex"
    again = _run(admin, check["id"])
    assert again["results"][0]["status_since"] == passed["results"][0]["status_since"]

    # The link left the neighbor tables: its result goes, and the run says there is nothing to compare.
    asyncio.run(pg_execute("DELETE FROM topology_links"))
    empty = _run(admin, check["id"])
    assert empty["results"] == [] and len(empty["warnings"]) == 1 and "Nothing to compare" in empty["warnings"][0]
    assert asyncio.run(_results(check["id"])) == 0


def test_which_links_a_run_covers_and_what_cannot_be_run(admin):
    t = _tree(admin)
    asyncio.run(_link(t, far="b1", speed=10000))
    # Both ends must be in the selection, unless one end is enough.
    inside = _make(admin, selection={"groups": [t["a"]]})
    assert _run(admin, inside["id"])["results"] == []
    either = _make(admin, name="Either end", selection={"groups": [t["a"]]}, params={"one_end": True})
    assert [r["result"] for r in _run(admin, either["id"])["results"]] == ["pass"]

    # A kind that is not evaluated yet, and a check that is switched off.
    gateways = _make(admin, name="Gateways", kind="gateway_group")
    refused = admin.post(f"{API}/{gateways['id']}/run")
    assert refused.status_code == 409 and "not evaluated yet" in refused.text
    assert admin.get(f"{API}/{gateways['id']}/results").json()["evaluated"] is False
    off = admin.put(f"{API}/{either['id']}", json={"revision": 1, "enabled": False})
    assert off.status_code == 200, off.text
    refused = admin.post(f"{API}/{either['id']}/run")
    assert refused.status_code == 409 and "switched off" in refused.text
    assert admin.post(f"{API}/999999/run").status_code == 404 and admin.get(f"{API}/999999/results").status_code == 404


def test_a_check_changed_during_its_evaluation_stores_nothing(admin):
    t = _tree(admin)
    check = _make(admin)
    asyncio.run(_result(check["id"], "link:kept", [t["a1"], t["a2"]]))
    result = {"subject_key": "link:new", "subject_kind": "link", "host_ids": [t["a1"]], "result": "pass", "summary": ""}
    now = datetime.now(UTC)
    # An evaluation that read the check at an older revision: all of it is dropped.
    assert asyncio.run(db.store_design_check_results(check["id"], [result], revision=0, now=now)) is None
    assert asyncio.run(pg_fetchval("SELECT subject_key FROM design_check_results")) == "link:kept"
    assert asyncio.run(pg_fetchval("SELECT last_run_at FROM design_checks WHERE id = $1", check["id"])) is None
    # At the revision it was read at, the results are replaced as one.
    assert asyncio.run(db.store_design_check_results(check["id"], [result], revision=1, now=now)) == {"pass": 1}
    assert asyncio.run(pg_fetchval("SELECT subject_key FROM design_check_results")) == "link:new"


def test_a_limited_user_sees_only_results_whose_devices_are_all_theirs(admin):
    t = _tree(admin)
    asyncio.run(_link(t))
    asyncio.run(_link(t, far="b1"))
    check = _make(admin)
    path = f"{API}/{check['id']}"
    assert _run(admin, check["id"])["counts"]["fail"] == 2

    limited = user_client(admin, "dc-results", features=["monitoring", "monitoring.write"], write_groups=[t["a"]])
    seen = limited.get(f"{path}/results")
    assert seen.status_code == 200, seen.text
    # The link to the hidden firewall is neither listed nor counted, and its device is not named.
    assert seen.json()["counts"] == {"fail": 1, "not_read": 0, "excepted": 0, "pass": 0}
    assert [r["host_ids"] for r in seen.json()["results"]] == [[t["a1"], t["a2"]]]
    assert "edge-fw1" not in seen.text
    # The list counts for them what the results list for them.
    assert limited.get(API).json()[0]["counts"] == seen.json()["counts"]
    assert admin.get(API).json()[0]["counts"]["fail"] == 2
    # A run covers devices by a filter, so it is not theirs to start.
    assert limited.post(f"{path}/run").status_code == 403
    assert len(admin.get(f"{path}/results").json()["results"]) == 2


# ── Running a check of what routing should look like ─────────────────────────

# Invented route tables: a Cisco IOS XE one whose default route goes through
# the firewall's address, and a FortiOS one with no default route.
_IOS_ROUTES = """\
Gateway of last resort is 198.51.100.11 to network 0.0.0.0

S*    0.0.0.0/0 [1/0] via 198.51.100.11
C        192.0.2.0/24 is directly connected, GigabitEthernet0/0/0
"""
_FORTIOS_ROUTES = """\
Routing table for VRF=0
S       203.0.113.0/24 [10/0] via 192.0.2.11, port1, [1/0]
C       198.51.100.0/24 is directly connected, port1
"""


async def _table(host_id: int, text: str) -> bool:
    """Store a route table as a read of the device does; whether a row was written."""
    written, _previous = await route_capture.store_route_snapshot(host_id, text, 2, monitor=False)
    return written


def _by_device(ran: dict) -> dict[str, dict]:
    return {result["ends"][0]["device"]: result for result in ran["results"]}


def test_running_a_default_route_check_on_two_platforms(admin):
    t = _tree(admin)
    assert asyncio.run(_table(t["a1"], _IOS_ROUTES)) and asyncio.run(_table(t["b1"], _FORTIOS_ROUTES))
    check = _make(admin, name="A default route everywhere", kind="default_route", params={"learned": "static"})
    assert check["params"] == {"learned": "static"} and check["second_device_count"] is None
    assert admin.get(f"{API}/{check['id']}/results").json()["evaluated"] is True

    ran = _run(admin, check["id"])
    assert ran["counts"] == {"fail": 1, "not_read": 1, "excepted": 0, "pass": 1} and ran["warnings"] == []
    found = _by_device(ran)
    router, firewall, unread = (found[f"{name}.example.com"] for name in ("dist-01", "edge-fw1", "dist-02"))
    assert (router["result"], router["subject_key"], router["subject_kind"]) == (
        "pass",
        f"default_route:{t['a1']}",
        "device",
    )
    assert router["summary"] == "dist-01.example.com has a default route through 198.51.100.11"
    assert router["ends"][0]["value"]["next_hops"] == ["198.51.100.11"] and router["ends"][0]["read_at"]
    assert (firewall["result"], firewall["difference_key"]) == ("fail", "default:none")
    assert firewall["summary"] == "edge-fw1.example.com has no default route" and firewall["host_ids"] == [t["b1"]]
    # A device whose route table was never collected is not read: no pass, no failure.
    assert unread["result"] == "not_read" and "never collected" in unread["summary"]

    # The failure can be accepted like any other.
    _grant(admin, check["id"], subject_key=firewall["subject_key"], difference_key="default:none")
    assert _by_device(_run(admin, check["id"]))["edge-fw1.example.com"]["result"] == "excepted"


def test_a_route_table_is_as_old_as_the_last_read_that_found_it_unchanged(admin):
    t = _tree(admin)
    assert asyncio.run(_table(t["a1"], _IOS_ROUTES))
    # The table was stored long ago: by its age alone it is not read.
    old = "UPDATE route_snapshots SET captured_at = '2020-01-01 00:00:00' WHERE host_id = $1"
    asyncio.run(pg_execute(old, t["a1"]))
    check = _make(admin, name="Default", kind="default_route", selection={"groups": [t["a"]]})
    stale = _by_device(_run(admin, check["id"]))["dist-01.example.com"]
    assert stale["result"] == "not_read" and "last read" in stale["summary"]
    # A read finds the same table: no new row, and the reading is recent again.
    assert asyncio.run(_table(t["a1"], _IOS_ROUTES)) is False
    rows = "SELECT COUNT(*) FROM route_snapshots WHERE host_id = $1 AND checked_at IS NOT NULL"
    assert asyncio.run(pg_fetchval(rows, t["a1"])) == 1
    assert _by_device(_run(admin, check["id"]))["dist-01.example.com"]["result"] == "pass"


def test_a_path_check_names_the_devices_of_the_preferred_and_the_backup_path(admin):
    t = _tree(admin)
    asyncio.run(_table(t["a1"], _IOS_ROUTES))
    firewalls = {"groups": [t["b"]]}
    body = {"name": "Out through the firewall", "kind": "route_path", "selection": {"groups": [t["a"]]}}
    # The preferred path needs its devices, and the backup path a selection that exists.
    refused = admin.post(API, json={**body, "params": {"network": "default"}})
    assert refused.status_code == 400 and "second_selection" in refused.text
    gone = {"network": "default", "backup_via": {"dynamic_group_id": 999999}}
    refused = admin.post(API, json={**body, "params": gone, "second_selection": firewalls})
    assert refused.status_code == 400 and "params.backup_via" in refused.text
    preview = admin.post(
        f"{API}/preview",
        json={"kind": "route_path", "params": {"network": "default"}, "selection": ALL, "second_selection": firewalls},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["params"] == {"network": "0.0.0.0/0", "backup_via": None} and preview.json()["warnings"] == []

    check = _make(admin, **body, params={"network": "default"}, second_selection=firewalls)
    assert (check["device_count"], check["second_device_count"]) == (2, 1)
    found = _by_device(_run(admin, check["id"]))
    # The next hop is the address the firewall is managed at.
    router = found["dist-01.example.com"]
    assert router["result"] == "pass" and router["host_ids"] == sorted([t["a1"], t["b1"]])
    assert router["summary"] == "dist-01.example.com reaches 0.0.0.0/0 through edge-fw1.example.com"
    assert found["dist-02.example.com"]["result"] == "not_read"

    # With a backup path asked for and no BGP table collected, the backup is not read.
    backed = _make(
        admin,
        **{**body, "name": "With a backup"},
        params={"network": "default", "backup_via": firewalls},
        second_selection=firewalls,
    )
    router = _by_device(_run(admin, backed["id"]))["dist-01.example.com"]
    assert router["result"] == "not_read" and "its backup path could not be read" in router["summary"]


def test_a_router_id_check_with_nothing_collected_is_not_read(admin):
    t = _tree(admin)
    check = _make(admin, name="Router IDs", kind="unique_router_id", params={"protocol": "ospf"})
    ran = _run(admin, check["id"])
    assert ran["counts"] == {"fail": 0, "not_read": 1, "excepted": 0, "pass": 0}
    [result] = ran["results"]
    assert (result["subject_key"], result["subject_kind"]) == ("router_id:ospf", "set")
    assert result["host_ids"] == sorted([t["a1"], t["a2"], t["b1"]])
    assert all("OSPF never collected" in end["reason"] for end in result["ends"])


# ── Running a check of what redundancy should look like ──────────────────────


async def _neighbor(source: int, target: int, port: str) -> None:
    """A row of ``source``'s neighbor table that names ``target`` on ``port``."""
    await pg_execute(
        """INSERT INTO topology_links
               (source_host_id, source_ip, source_interface, target_host_id, target_device_name, target_interface)
           VALUES ($1, '198.51.100.11', $3, $2, $4, 'Te1/1/1')""",
        source,
        target,
        port,
        f"neighbor-{target}",
    )


async def _root(host_id: int, root: str, *, is_root: bool = False) -> None:
    """What a device reports as the spanning tree root of VLAN 20."""
    await pg_execute("DELETE FROM stp_port_states WHERE host_id = $1", host_id)
    await pg_execute(
        """INSERT INTO stp_port_states (host_id, vlan_id, bridge_port, interface_name, root_bridge_id, is_root_bridge)
           VALUES ($1, 20, 1, 'Te1/0/1', $2, $3)""",
        host_id,
        root,
        int(is_root),
    )


def test_running_a_check_of_a_minimum_number_of_links(admin):
    t = _tree(admin)
    check = _make(
        admin,
        name="Two uplinks",
        kind="linked_to",
        params={"min_links": 2},
        selection={"groups": [t["b"]]},
        second_selection={"groups": [t["a"]]},
    )
    assert admin.get(f"{API}/{check['id']}/results").json()["evaluated"] is True
    # Neighbors never collected: not read, neither a pass nor a failure.
    [unread] = _run(admin, check["id"])["results"]
    assert (unread["result"], unread["subject_key"], unread["subject_kind"]) == (
        "not_read",
        f"linked:{t['b1']}",
        "device",
    )
    assert "its neighbors were never collected" in unread["summary"]
    # One link of the two needed.
    asyncio.run(_neighbor(t["b1"], t["a1"], "port1"))
    [short] = _run(admin, check["id"])["results"]
    assert (short["result"], short["difference_key"]) == ("fail", "links:1of2")
    assert short["summary"] == (
        "edge-fw1.example.com has links to 1 of the 2 devices needed (dist-01.example.com only)"
    )
    # The second link is reported by the other side.
    asyncio.run(_neighbor(t["a2"], t["b1"], "Te1/0/9"))
    ran = _run(admin, check["id"])
    assert ran["counts"] == {"fail": 0, "not_read": 0, "excepted": 0, "pass": 1} and ran["warnings"] == []
    assert ran["results"][0]["host_ids"] == sorted([t["a1"], t["a2"], t["b1"]])


def test_running_a_check_of_the_intended_spanning_tree_root(admin):
    t = _tree(admin)
    # The firewall group stands for the intended root; the two switches are read.
    body = {"kind": "root_in_set", "selection": {"groups": [t["b"]]}, "second_selection": {"groups": [t["a"]]}}
    # One intended root is enough: no warning that there is nothing to compare.
    assert admin.post(f"{API}/preview", json=body).json()["warnings"] == []
    check = _make(admin, name="Root of every VLAN", **body)
    # Nothing collected: each device read has a result of its own, not read.
    ran = _run(admin, check["id"])
    assert ran["counts"] == {"fail": 0, "not_read": 2, "excepted": 0, "pass": 0}
    assert {r["subject_key"] for r in ran["results"]} == {f"root:device:{t['a1']}", f"root:device:{t['a2']}"}

    bridge, other = "24596 0000.5e00.5301", "32788 0000.5e00.5307"
    asyncio.run(_root(t["b1"], bridge, is_root=True))
    asyncio.run(_root(t["a1"], bridge))
    # One of the two devices read was not collected yet: still not read.
    [partly] = _run(admin, check["id"])["results"]
    assert (partly["result"], partly["subject_key"]) == ("not_read", "root:20")
    asyncio.run(_root(t["a2"], bridge))
    [agreed] = _run(admin, check["id"])["results"]
    assert (agreed["result"], agreed["subject_kind"]) == ("pass", "vlan")
    assert agreed["summary"] == "The root of VLAN 20 is edge-fw1.example.com"
    assert agreed["host_ids"] == sorted([t["a1"], t["a2"]])

    # dist-01 takes the root over: a failure that names it.
    asyncio.run(_root(t["a1"], other, is_root=True))
    [taken] = _run(admin, check["id"])["results"]
    assert (taken["result"], taken["difference_key"]) == ("fail", f"root:20:{t['a1']}")
    assert taken["summary"] == "The root of VLAN 20 is dist-01.example.com, which is not in the selection"


# ── Running a check of which traffic must pass or must never pass ────────────


def test_running_a_traffic_check_with_no_network_collected_is_not_read(admin):
    t = _tree(admin)
    body = {
        "kind": "traffic_denied",
        "selection": {"groups": [t["a"]]},
        "params": {"protocol": "tcp", "port": 23, "to_zone": "servers"},
    }
    # The devices the traffic goes to are a selection of their own.
    missing = admin.post(API, json=_body(name="No telnet to the servers", **body))
    assert missing.status_code == 400 and "second_selection" in missing.text
    body["second_selection"] = {"groups": [t["b"]]}
    assert admin.post(f"{API}/preview", json=body).json()["warnings"] == []
    check = _make(admin, name="No telnet to the servers", **body)
    assert check["params"] == {
        "protocol": "tcp",
        "port": 23,
        "from_zone": "",
        "to_zone": "servers",
        "from_networks": [],
        "to_networks": [],
    }
    assert (check["device_count"], check["second_device_count"]) == (2, 1)
    assert admin.get(f"{API}/{check['id']}/results").json()["evaluated"] is True

    # No route table and no configuration was collected: which networks the devices hold is not
    # known, so nothing is traced and every chosen device is not read. Never a pass.
    ran = _run(admin, check["id"])
    assert ran["counts"] == {"fail": 0, "not_read": 3, "excepted": 0, "pass": 0}
    assert ran["warnings"] == [] and ran["cut_short"] is False
    assert {r["subject_key"] for r in ran["results"]} == {f"device:{t[key]}" for key in ("a1", "a2", "b1")}
    for result in ran["results"]:
        assert result["subject_kind"] == "device" and "its networks are not known" in result["summary"]
        assert result["path"] == [] and result["reply_path"] == []


# ── The schedule, two servers, a restart, a device that does not answer ──────


@pytest.fixture
def no_failures(monkeypatch):
    """No check is held back by a failure of an earlier test."""
    monkeypatch.setattr(dcr, "_failed", {})


async def _last_run(check_id: int, minutes_ago: int) -> None:
    await pg_execute(
        "UPDATE design_checks SET last_run_at = now() - make_interval(mins => $2) WHERE id = $1", check_id, minutes_ago
    )


async def _column(check_id: int, column: str):
    assert column in ("last_run_at", "run_claim", "run_claimed_at")
    return await pg_fetchval(f"SELECT {column} FROM design_checks WHERE id = $1", check_id)


async def _claim_due(claim: str) -> list[dict]:
    now = datetime.now(UTC)
    stale = now - timedelta(seconds=dcr.CLAIM_SECONDS)
    return await db.claim_due_design_checks(now, claim=claim, stale_before=stale, kinds=dcr.EVALUATED)


def _link_key(t: dict[str, int], far: str = "a2") -> str:
    return f"link:{t['a1']}:te1/0/1|{t[far]}:te1/0/2"


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_check_runs_when_its_interval_has_passed(admin, no_failures):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin, interval_minutes=15)
    never = [
        _make(admin, name="Only by hand", interval_minutes=0),
        _make(admin, name="Switched off", enabled=False),
        # A kind that is not evaluated yet is not claimed either.
        _make(admin, name="Gateways", kind="gateway_group"),
    ]

    # Never run: due at once. The results are those a run by hand stores.
    assert asyncio.run(dcr.run_due_checks()) == [check["id"]]
    shown = admin.get(f"{API}/{check['id']}/results").json()
    assert shown["last_run_at"] and shown["counts"] == {"fail": 1, "not_read": 0, "excepted": 0, "pass": 0}
    assert shown["results"][0]["subject_key"] == _link_key(t)
    assert asyncio.run(_column(check["id"], "run_claim")) == ""

    # Not again before the interval has passed, however often the schedule is looked at.
    assert asyncio.run(dcr.run_due_checks()) == []
    asyncio.run(_last_run(check["id"], 14))
    assert asyncio.run(dcr.run_due_checks()) == []
    asyncio.run(_last_run(check["id"], 16))
    assert asyncio.run(dcr.run_due_checks()) == [check["id"]]
    # Two runs with the same answer are one stretch of the history.
    history = admin.get(f"{API}/{check['id']}/history").json()["history"]
    assert [(row["result"], row["ended_at"]) for row in history] == [("fail", None)]

    for other in never:
        assert asyncio.run(_column(other["id"], "last_run_at")) is None
        assert asyncio.run(_results(other["id"])) == 0

    # A changed selection makes the check due at once.
    present = admin.get(f"{API}/{check['id']}").json()
    changed = admin.put(
        f"{API}/{check['id']}", json={"revision": present["revision"], "selection": {"groups": [t["a"]]}}
    )
    assert changed.status_code == 200, changed.text
    assert asyncio.run(dcr.run_due_checks()) == [check["id"]]


def test_two_servers_run_a_check_once_per_interval(admin, no_failures):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)
    path = f"{API}/{check['id']}"

    # Both servers look at the schedule at the same moment: one of them gets the check.
    async def both() -> list[list[dict]]:
        return list(await asyncio.gather(_claim_due("server-a"), _claim_due("server-b")))

    first, second = asyncio.run(both())
    assert sorted([len(first), len(second)]) == [0, 1]
    holder = "server-a" if first else "server-b"
    assert asyncio.run(_column(check["id"], "run_claim")) == holder

    # While it evaluates, the other server starts nothing, and a run by hand
    # is answered with what is stored.
    assert asyncio.run(dcr.run_due_checks()) == []
    ran = _run(admin, check["id"])
    assert ran["running"] is True and ran["warnings"] == [dcr.RUNNING]
    assert ran["results"] == [] and ran["last_run_at"] is None

    # The holder stores its results and gives the check up.
    result = {
        "subject_key": _link_key(t),
        "subject_kind": "link",
        "host_ids": [t["a1"], t["a2"]],
        "result": "pass",
        "summary": "",
    }
    now = datetime.now(UTC)
    assert asyncio.run(db.store_design_check_results(check["id"], [result], revision=1, now=now)) == {"pass": 1}
    asyncio.run(db.release_design_check_claim(check["id"], holder))
    assert asyncio.run(_column(check["id"], "run_claim")) == ""
    # The other server finds the run of this interval made.
    assert asyncio.run(dcr.run_due_checks()) == []
    assert asyncio.run(_claim_due("server-b")) == []

    # An interval later, two passes at once still make one run.
    asyncio.run(_last_run(check["id"], 61))

    async def two_passes() -> list[int]:
        one, two = await asyncio.gather(dcr.run_due_checks(), dcr.run_due_checks())
        return [*one, *two]

    assert asyncio.run(two_passes()) == [check["id"]]
    history = admin.get(f"{path}/history").json()["history"]
    # The pass the first server stored ended with the failure the run found: two stretches, no third.
    assert [(row["result"], row["ended_at"] is None) for row in history] == [("fail", True), ("pass", False)]
    # Nothing holds the check any more: a run by hand evaluates.
    assert _run(admin, check["id"])["running"] is False


def test_a_server_that_stops_partway_leaves_the_check_due(admin, no_failures, monkeypatch):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)

    # A server claims the run and stops before it stored anything.
    assert [claimed["id"] for claimed in asyncio.run(_claim_due("stopped-server"))] == [check["id"]]
    assert asyncio.run(_column(check["id"], "last_run_at")) is None and asyncio.run(_results(check["id"])) == 0
    # Its claim is fresh: nobody else starts the check yet.
    assert asyncio.run(dcr.run_due_checks()) == []
    assert _run(admin, check["id"])["running"] is True
    assert asyncio.run(_results(check["id"])) == 0

    # The claim was not renewed for longer than a running evaluation would leave it.
    minutes = dcr.CLAIM_SECONDS // 60 + 1
    asyncio.run(
        pg_execute(
            "UPDATE design_checks SET run_claimed_at = now() - make_interval(mins => $2) WHERE id = $1",
            check["id"],
            minutes,
        )
    )
    assert asyncio.run(dcr.run_due_checks()) == [check["id"]]
    assert asyncio.run(_results(check["id"])) == 1
    assert asyncio.run(_column(check["id"], "run_claim")) == ""

    # The stopped server's late word does not take the check from the one that holds it now.
    now = datetime.now(UTC)
    stale = now - timedelta(seconds=dcr.CLAIM_SECONDS)
    assert asyncio.run(db.claim_design_check(check["id"], claim="next", now=now, stale_before=stale)) is True
    assert asyncio.run(db.renew_design_check_claim(check["id"], "stopped-server", now)) is False
    asyncio.run(db.release_design_check_claim(check["id"], "stopped-server"))
    assert asyncio.run(_column(check["id"], "run_claim")) == "next"
    asyncio.run(db.release_design_check_claim(check["id"], "next"))

    # An evaluation that fails stores nothing, gives the check up and leaves it due;
    # this server leaves it alone for a while and a run by hand still works.
    asyncio.run(_last_run(check["id"], 61))
    before = asyncio.run(_column(check["id"], "last_run_at"))
    calls = []

    async def broken(*_args):
        calls.append(1)
        raise RuntimeError("no answer")

    with monkeypatch.context() as patched:
        patched.setattr(dcr, "_evaluate", broken)
        assert asyncio.run(dcr.run_due_checks()) == []
        assert asyncio.run(dcr.run_due_checks()) == []
    assert calls == [1] and check["id"] in dcr._failed
    assert asyncio.run(_column(check["id"], "run_claim")) == ""
    assert asyncio.run(_column(check["id"], "last_run_at")) == before
    assert asyncio.run(_results(check["id"])) == 1
    assert _run(admin, check["id"])["running"] is False
    assert check["id"] not in dcr._failed


def test_a_device_that_stops_answering_keeps_when_it_began_to_differ(admin, no_failures):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)
    path = f"{API}/{check['id']}"
    failed = _run(admin, check["id"])["results"][0]
    assert failed["result"] == "fail" and failed["differing_since"] == failed["status_since"]

    # The difference was found two hours ago.
    began = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    asyncio.run(pg_execute("UPDATE design_check_results SET differing_since = $1, status_since = $1", began))
    asyncio.run(pg_execute("UPDATE design_check_history SET differing_since = $1, began_at = $1", began))

    async def read_at(when: datetime) -> None:
        """dist-02's port table was last collected at ``when``."""
        stamp = when.strftime("%Y-%m-%d %H:%M:%S")
        await pg_execute("UPDATE interface_inventory SET collected_at = $2 WHERE host_id = $1", t["a2"], stamp)

    def scheduled_run() -> dict:
        asyncio.run(_last_run(check["id"], 61))
        assert asyncio.run(dcr.run_due_checks()) == [check["id"]]
        return admin.get(f"{path}/results").json()["results"][0]

    # dist-02 stopped answering its collection three days ago: its reading is older than the
    # check accepts. Neither a pass nor a failure, and the time the link began to differ stays.
    asyncio.run(read_at(datetime.now(UTC) - timedelta(days=3)))
    unread = scheduled_run()
    assert unread["result"] == "not_read" and "last read 3 days ago" in unread["summary"]
    assert unread["differing_since"] == _iso(began) and unread["status_since"] != _iso(began)
    shown = admin.get(f"{path}/history").json()
    newest, oldest = shown["history"]
    assert (newest["result"], newest["ended_at"], newest["differing_since"]) == ("not_read", None, _iso(began))
    assert (oldest["result"], oldest["began_at"]) == ("fail", _iso(began)) and oldest["ended_at"]
    assert oldest["difference_key"] == "speed:10000|1000" and oldest["host_ids"] == [t["a1"], t["a2"]]
    assert shown["devices"] == [
        {"host_id": t["a1"], "device": "dist-01.example.com", "since": _iso(began), "subjects": 1, "not_read": True},
        {"host_id": t["a2"], "device": "dist-02.example.com", "since": _iso(began), "subjects": 1, "not_read": True},
    ]
    # It still does not answer at the next run: nothing new in the history.
    assert scheduled_run()["result"] == "not_read"
    assert len(admin.get(f"{path}/history").json()["history"]) == 2

    # It answers again and still differs: the same difference, since the same time.
    asyncio.run(read_at(datetime.now(UTC)))
    back = scheduled_run()
    assert back["result"] == "fail" and back["differing_since"] == _iso(began)
    shown = admin.get(f"{path}/history").json()
    assert [row["result"] for row in shown["history"]] == ["fail", "not_read", "fail"]
    assert shown["history"][0]["differing_since"] == _iso(began) and shown["history"][1]["ended_at"]
    assert [device["not_read"] for device in shown["devices"]] == [False, False]

    # Both ends agree: nothing differs any more, and the history keeps what did.
    asyncio.run(_far_speed(t["a2"], 10000))
    passed = scheduled_run()
    assert passed["result"] == "pass" and passed["differing_since"] is None
    shown = admin.get(f"{path}/history").json()
    assert shown["devices"] == []
    assert [row["result"] for row in shown["history"]] == ["pass", "fail", "not_read", "fail"]
    assert shown["history"][0]["differing_since"] is None

    # The link left the neighbor tables: its stretch ends; switching the check off ends any other.
    asyncio.run(pg_execute("DELETE FROM topology_links"))
    asyncio.run(_last_run(check["id"], 61))
    assert asyncio.run(dcr.run_due_checks()) == [check["id"]]
    assert all(row["ended_at"] for row in admin.get(f"{path}/history").json()["history"])


def test_the_history_of_a_limited_user_and_of_one_device(admin, no_failures):
    t = _tree(admin)
    asyncio.run(_link(t))
    asyncio.run(_link(t, far="b1"))
    check = _make(admin)
    path = f"{API}/{check['id']}"
    assert _run(admin, check["id"])["counts"]["fail"] == 2

    whole = admin.get(f"{path}/history").json()
    assert {tuple(row["host_ids"]) for row in whole["history"]} == {(t["a1"], t["a2"]), (t["a1"], t["b1"])}
    # dist-01 is an end of both links.
    assert [(d["host_id"], d["subjects"]) for d in whole["devices"]] == [(t["a1"], 2), (t["a2"], 1), (t["b1"], 1)]
    one = admin.get(f"{path}/history", params={"host_id": t["b1"]}).json()
    assert [row["host_ids"] for row in one["history"]] == [[t["a1"], t["b1"]]]
    assert [(d["host_id"], d["subjects"]) for d in one["devices"]] == [(t["a1"], 1), (t["b1"], 1)]
    assert len(admin.get(f"{path}/history", params={"limit": 1}).json()["history"]) == 1
    assert admin.get(f"{path}/history", params={"limit": 0}).status_code == 422
    assert admin.get(f"{API}/999999/history").status_code == 404

    # The link to the hidden firewall is not in a limited user's history, and its device is not named.
    limited = user_client(admin, "dc-history", features=["monitoring"], read_groups=[t["a"]])
    seen = limited.get(f"{path}/history")
    assert seen.status_code == 200, seen.text
    assert [row["host_ids"] for row in seen.json()["history"]] == [[t["a1"], t["a2"]]]
    assert [(d["host_id"], d["subjects"]) for d in seen.json()["devices"]] == [(t["a1"], 1), (t["a2"], 1)]
    assert "edge-fw1" not in seen.text


def test_the_history_is_kept_as_long_as_the_monitoring_history(admin):
    t = _tree(admin)
    check = _make(admin)
    now = datetime.now(UTC)

    async def stretch(subject: str, began_days: int, ended_days: int | None) -> None:
        await pg_execute(
            """INSERT INTO design_check_history
                   (check_id, subject_key, subject_kind, host_ids_json, result, began_at, ended_at)
               VALUES ($1, $2, 'link', $3, 'fail', $4, $5)""",
            check["id"],
            subject,
            str([t["a1"], t["a2"]]),
            now - timedelta(days=began_days),
            None if ended_days is None else now - timedelta(days=ended_days),
        )

    asyncio.run(stretch("link:ended-long-ago", 60, 40))
    asyncio.run(stretch("link:ended-lately", 20, 10))
    asyncio.run(stretch("link:still-differs", 400, None))

    async def kept() -> set[str]:
        return {row["subject_key"] for row in await pg_fetch("SELECT subject_key FROM design_check_history")}

    # The retention pass of the monitoring history, at 30 days: what ended before that goes;
    # the stretch a subject is still in stays whatever its age.
    step = dict(monitoring._retention_steps(30, 365))["design_check_history"]
    assert asyncio.run(step()) == 1
    assert asyncio.run(kept()) == {"link:ended-lately", "link:still-differs"}
    assert asyncio.run(step()) == 0
    # A longer retention keeps more; nothing is deleted twice.
    assert asyncio.run(db.prune_design_check_history(now - timedelta(days=5))) == 1
    assert asyncio.run(kept()) == {"link:still-differs"}

    # The history goes with its check.
    assert admin.delete(f"{API}/{check['id']}").status_code == 200
    assert asyncio.run(kept()) == set()


# ── Alerts ───────────────────────────────────────────────────────────────────


@pytest.fixture
def sent(admin, monkeypatch):
    """The notices of new and resolved alerts, in place of the channels."""
    out: dict[str, list[dict]] = {"raised": [], "resolved": []}

    async def _raised(alert: dict) -> None:
        out["raised"].append(alert)

    async def _resolved(alert: dict) -> None:
        out["resolved"].append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _raised)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)
    return out


async def _alerts_of(check_id: int) -> list[dict]:
    """The open alerts of a check."""
    rows = await pg_fetch(
        """SELECT message, severity, value, host_id, subject_kind, subject_ref, subject_name, metric, alert_type
             FROM monitoring_alerts WHERE dedup_key = $1 AND acknowledged = 0""",
        dc.alert_key(check_id),
    )
    return [dict(row) for row in rows]


def _alert(check_id: int) -> dict:
    (alert,) = asyncio.run(_alerts_of(check_id))
    return alert


NAME = "Same speed on both ends"


def test_what_the_results_ask_of_the_alert():
    fail = {"result": "fail", "last_read": "fail"}
    unread = {"result": "not_read", "last_read": ""}
    loud = {"alert_not_read": False, "quiet": lambda host_id: False}

    asked = dc.alert_decision([{**fail, "host_ids": [2, 1]}, {**fail, "host_ids": [2, 3]}], **loud)
    assert (asked["raise"], asked["hold"], asked["differing"], asked["unread"]) == (True, False, [1, 2, 3], [])
    names = {1: "dist-01", 2: "dist-02", 3: "edge-fw1"}
    assert (
        dc.alert_message(NAME, asked, names)
        == f'Design check "{NAME}" failed on 3 devices: dist-01, dist-02, edge-fw1.'
    )

    # Nothing to raise, nothing to hold: excepted and passing subjects, and ones never read.
    rows = [{"result": "excepted", "host_ids": [1, 2]}, {"result": "pass", "host_ids": []}, {**unread, "host_ids": [3]}]
    asked = dc.alert_decision(rows, **loud)
    assert (asked["raise"], asked["hold"], asked["agree"]) == (False, False, True)
    # Asked for: the devices not read are named apart from those that differ.
    asked = dc.alert_decision(
        [{**fail, "host_ids": [1, 2]}, {**unread, "host_ids": [2, 3]}], alert_not_read=True, quiet=lambda h: False
    )
    assert (asked["differing"], asked["unread"]) == ([1, 2], [3])
    assert dc.alert_message(NAME, asked, names).endswith("dist-01, dist-02. Not read: 1 device: edge-fw1.")
    asked = dc.alert_decision([{**unread, "host_ids": [3]}], alert_not_read=True, quiet=lambda h: False)
    assert dc.alert_message(NAME, asked, names) == f'Design check "{NAME}" could not be read on 1 device: edge-fw1.'

    # A subject that failed and is not read now raises nothing and lets nothing be resolved.
    asked = dc.alert_decision([{"result": "not_read", "last_read": "fail", "host_ids": [1, 2]}], **loud)
    assert (asked["raise"], asked["hold"]) == (False, True)
    # A silenced device takes its subject out, and it still differs.
    asked = dc.alert_decision([{**fail, "host_ids": [1, 2]}], alert_not_read=False, quiet=lambda host_id: host_id == 2)
    assert (asked["raise"], asked["hold"], asked["differing"]) == (False, True, [])
    # More devices than a text names are counted; a path outside the inventory has no device.
    many = dc.alert_decision([{**fail, "host_ids": list(range(1, 14))}], **loud)
    assert dc.alert_message(NAME, many, {}).endswith(" and 3 more.")
    outside = dc.alert_decision([{**fail, "host_ids": [0]}], **loud)
    assert outside["raise"] and "1 result with no inventory device" in dc.alert_message(NAME, outside, {})


def test_a_failed_check_raises_one_alert_updates_it_and_resolves_when_all_agree(admin, sent):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin, severity="critical")
    assert check["alert_not_read"] is False
    _run(admin, check["id"])

    # One alert, with no inventory host: it names the check and both devices.
    alert = _alert(check["id"])
    assert alert["message"] == f'Design check "{NAME}" failed on 2 devices: dist-01.example.com, dist-02.example.com.'
    assert (alert["severity"], alert["host_id"], alert["value"]) == ("critical", None, 2.0)
    assert (alert["alert_type"], alert["metric"]) == ("design_check", check["alert_metric"])
    assert (alert["subject_kind"], alert["subject_ref"], alert["subject_name"]) == (
        "design_check",
        str(check["id"]),
        NAME,
    )
    assert [(a["severity"], a["message"]) for a in sent["raised"]] == [("critical", alert["message"])]
    # Another pass and another run with the same results change nothing and send nothing.
    assert asyncio.run(dcr.raise_alerts()) == {"raised": 0, "updated": 0, "resolved": 0}
    _run(admin, check["id"])
    assert _alert(check["id"]) == alert and len(sent["raised"]) == 1

    # A second link differs too: the same alert names the third device, with no second notice.
    asyncio.run(_link(t, far="b1", speed=100))
    _run(admin, check["id"])
    alert = _alert(check["id"])
    assert alert["message"].endswith("3 devices: dist-01.example.com, dist-02.example.com, edge-fw1.example.com.")
    assert alert["value"] == 3.0 and len(sent["raised"]) == 1 and sent["resolved"] == []

    # The first link agrees: its device leaves the alert, which stays open for the other.
    asyncio.run(_far_speed(t["a2"], 10000))
    _run(admin, check["id"])
    assert _alert(check["id"])["message"].endswith("2 devices: dist-01.example.com, edge-fw1.example.com.")
    assert sent["resolved"] == []

    # All agree: resolved, with its recovery notice.
    asyncio.run(_far_speed(t["b1"], 10000))
    _run(admin, check["id"])
    assert asyncio.run(_alerts_of(check["id"])) == [] and len(sent["resolved"]) == 1 and len(sent["raised"]) == 1


def test_a_suppression_and_a_maintenance_window_silence_their_devices(admin, sent):
    t = _tree(admin)
    asyncio.run(_link(t))
    asyncio.run(_link(t, far="b1", speed=100))
    check = _make(admin)
    # The firewall is muted for this check's metric, and the switches' group is in a window
    # that silences alerts: both links fail, and nothing is raised.
    muted = asyncio.run(
        db.create_alert_suppression(
            "Firewall swap", "2099-01-01 00:00:00", host_id=t["b1"], metric=check["alert_metric"]
        )
    )
    window = asyncio.run(
        db.create_maintenance_window(
            "Switch work",
            (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            silence_alerts=True,
            group_ids=[t["a"]],
        )
    )
    assert _run(admin, check["id"])["counts"]["fail"] == 2
    assert asyncio.run(_alerts_of(check["id"])) == [] and sent["raised"] == []

    # The window is over: the next pass, with no new run, raises the alert about the link between
    # the switches. The link to the muted firewall stays out of it.
    asyncio.run(db.delete_maintenance_window(window))
    assert asyncio.run(dcr.raise_alerts())["raised"] == 1
    assert _alert(check["id"])["message"].endswith("2 devices: dist-01.example.com, dist-02.example.com.")
    # A suppression of another metric silences nothing here; the end of this one adds the firewall.
    asyncio.run(db.delete_alert_suppression(muted))
    asyncio.run(db.create_alert_suppression("Other", "2099-01-01 00:00:00", host_id=t["b1"], metric="cpu"))
    assert asyncio.run(dcr.raise_alerts()) == {"raised": 0, "updated": 1, "resolved": 0}
    assert _alert(check["id"])["message"].count("edge-fw1.example.com") == 1 and len(sent["raised"]) == 1

    # Muted while the alert is open: the alert is neither resolved nor raised again.
    asyncio.run(db.create_alert_suppression("Everything", "2099-01-01 00:00:00", metric=check["alert_metric"]))
    assert asyncio.run(dcr.raise_alerts()) == {"raised": 0, "updated": 0, "resolved": 0}
    assert len(asyncio.run(_alerts_of(check["id"]))) == 1 and sent["resolved"] == []


def test_an_exception_raises_nothing_and_closes_an_open_alert_without_a_notice(admin, sent):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)
    _run(admin, check["id"])
    assert len(sent["raised"]) == 1

    # The difference is accepted: at the next run the alert is closed, and that is no recovery.
    _grant(admin, check["id"], subject_key=_link_key(t), difference_key="speed:10000|1000")
    assert _run(admin, check["id"])["counts"]["excepted"] == 1
    assert asyncio.run(_alerts_of(check["id"])) == [] and sent["resolved"] == []
    # It raises nothing while it holds.
    _run(admin, check["id"])
    assert asyncio.run(dcr.raise_alerts()) == {"raised": 0, "updated": 0, "resolved": 0} and len(sent["raised"]) == 1

    # A wider difference is not what was accepted: a new alert.
    asyncio.run(_far_speed(t["a2"], 100))
    _run(admin, check["id"])
    assert len(asyncio.run(_alerts_of(check["id"]))) == 1 and len(sent["raised"]) == 2


def test_missing_data_neither_resolves_an_alert_nor_raises_one_unless_asked(admin, sent):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)
    path = f"{API}/{check['id']}"
    _run(admin, check["id"])
    alert = _alert(check["id"])

    # The far end cannot be read any more: that is not agreement. The alert stays as it is.
    asyncio.run(_far_speed(t["a2"], 0))
    assert _run(admin, check["id"])["counts"]["not_read"] == 1
    assert _alert(check["id"]) == alert and sent["resolved"] == []

    # The link leaves the neighbor tables (a collection that failed): the subject is kept as
    # not read, and the alert stays.
    asyncio.run(pg_execute("DELETE FROM topology_links"))
    (gone,) = _run(admin, check["id"])["results"]
    assert (gone["result"], gone["summary"], gone["subject_key"]) == ("not_read", "No longer reported", _link_key(t))
    assert gone["absent_since"] and gone["differing_since"] and gone["host_ids"] == [t["a1"], t["a2"]]
    (again,) = _run(admin, check["id"])["results"]
    assert again["absent_since"] == gone["absent_since"]
    assert _alert(check["id"]) == alert and sent["resolved"] == []

    # It is reported again and still differs: the same alert, no second notice.
    asyncio.run(_link(t))
    asyncio.run(_far_speed(t["a2"], 1000))
    (back,) = _run(admin, check["id"])["results"]
    assert (back["result"], back["absent_since"]) == ("fail", None)
    assert _alert(check["id"]) == alert and len(sent["raised"]) == 1

    # Gone for longer than it is kept: forgotten, and the alert is closed with no notice.
    asyncio.run(pg_execute("DELETE FROM topology_links"))
    _run(admin, check["id"])
    asyncio.run(pg_execute("UPDATE design_check_results SET absent_since = now() - interval '8 days'"))
    assert _run(admin, check["id"])["results"] == []
    assert asyncio.run(_alerts_of(check["id"])) == [] and sent["resolved"] == []

    # A link never read raises nothing...
    asyncio.run(_link(t))
    asyncio.run(_far_speed(t["a2"], 0))
    assert _run(admin, check["id"])["counts"]["not_read"] == 1
    assert asyncio.run(_alerts_of(check["id"])) == [] and len(sent["raised"]) == 1
    # ...until the check asks for an alert on missing data. That keeps its results and exceptions.
    asked = admin.put(path, json={"revision": check["revision"], "alert_not_read": True})
    assert asked.status_code == 200 and asked.json()["alert_not_read"] is True, asked.text
    assert asyncio.run(_results(check["id"])) == 1
    assert asyncio.run(dcr.raise_alerts())["raised"] == 1
    assert _alert(check["id"])["message"] == (
        f'Design check "{NAME}" could not be read on 2 devices: dist-01.example.com, dist-02.example.com.'
    )
    # Read and agreeing: resolved, with its notice.
    asyncio.run(_far_speed(t["a2"], 10000))
    _run(admin, check["id"])
    assert asyncio.run(_alerts_of(check["id"])) == [] and len(sent["resolved"]) == 1


def test_a_selection_that_no_longer_covers_a_device_drops_its_subject_and_its_alert(admin, sent):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)
    path = f"{API}/{check['id']}"
    _run(admin, check["id"])
    assert len(asyncio.run(_alerts_of(check["id"]))) == 1

    # The check is narrowed to the other site: the link is no longer asked about, so it is not
    # kept as missing.
    narrowed = admin.put(path, json={"revision": check["revision"], "selection": {"groups": [t["b"]]}})
    assert narrowed.status_code == 200, narrowed.text
    assert _run(admin, check["id"])["results"] == []
    assert asyncio.run(_alerts_of(check["id"])) == [] and sent["resolved"] == []


def test_a_restart_between_storing_results_and_alerting_is_repaired_by_the_next_pass(admin, sent, monkeypatch):
    t = _tree(admin)
    asyncio.run(_link(t))
    check = _make(admin)
    path = f"{API}/{check['id']}"

    async def stopped(check_id: int) -> None:
        """The server stopped after the results were stored."""

    with monkeypatch.context() as patched:
        patched.setattr(dcr, "_alerts_after_run", stopped)
        assert _run(admin, check["id"])["counts"]["fail"] == 1
    assert asyncio.run(_alerts_of(check["id"])) == []
    # The next look of the schedule raises it from the stored results, once.
    assert asyncio.run(dcr.raise_alerts())["raised"] == 1
    assert asyncio.run(dcr.raise_alerts())["raised"] == 0 and len(sent["raised"]) == 1

    # An operator acknowledged it: it is held while the check still fails, not raised again.
    asyncio.run(pg_execute("UPDATE monitoring_alerts SET acknowledged = 1, acknowledged_by = 'admin'"))
    assert asyncio.run(dcr.raise_alerts()) == {"raised": 0, "updated": 0, "resolved": 0}
    assert len(sent["raised"]) == 1

    # A check switched off whose alert was left open (the server stopped before resolving it).
    other = _make(admin, name="Other")
    _run(admin, other["id"])
    assert len(asyncio.run(_alerts_of(other["id"]))) == 1
    asyncio.run(pg_execute("UPDATE design_checks SET enabled = 0 WHERE id = $1", other["id"]))
    assert asyncio.run(dcr.raise_alerts())["resolved"] == 1
    assert asyncio.run(_alerts_of(other["id"])) == []
    # Deleting a check resolves its alert.
    assert admin.delete(path).status_code == 200
    held = "SELECT COUNT(*) FROM monitoring_alerts WHERE dedup_key = $1 AND cleared_at IS NULL"
    assert asyncio.run(pg_fetchval(held, dc.alert_key(check["id"]))) == 0
