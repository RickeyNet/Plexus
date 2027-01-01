"""Design check suggestions (``netcontrol/design_suggestions.py`` and
``/api/monitoring/design-suggestions``): what is suggested from the
neighbors, pairs, roots and link settings the network shows now, where a
network already disagrees with itself, accepting one or several, a rejected
suggestion that does not come back, two users on one suggestion, and who
may. Every name, address and serial number is invented."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol import (
    design_links as dl,
    design_redundancy as dn,
    design_routing as dr,
    design_suggestions as ds,
    object_scope,
)
from netcontrol.routes import design_checks as dcr, design_suggestions as dsr

from mcp_helpers import CsrfClient, admin_client, user_client
from pg_raw import fetchval as pg_fetchval
from test_design_checks import API, _far_speed, _link, _root, _run, _tree

SUGGESTIONS = "/api/monitoring/design-suggestions"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
FRESH = NOW - timedelta(hours=1)
OLD = NOW - timedelta(days=10)

DIST1, DIST2, ACCESS1, ACCESS2, ACCESS3, FW = 1, 2, 3, 4, 5, 6
DISTRIBUTION = {"label": "Distribution", "selection": {"role_id": [2]}, "hosts": [DIST1, DIST2]}
ACCESS = {"label": "Access", "selection": {"role_id": [1]}, "hosts": [ACCESS1, ACCESS2, ACCESS3]}
FIREWALLS = {"label": "Firewalls", "selection": {"role_id": [3]}, "hosts": [FW]}
SETS = [ACCESS, DISTRIBUTION, FIREWALLS]
# Every access switch has both distribution switches as neighbors but
# access-03, which has one; the two distribution switches see each other.
LINKED = {
    ACCESS1: {DIST1, DIST2},
    ACCESS2: {DIST1, DIST2},
    ACCESS3: {DIST1},
    DIST1: {ACCESS1, ACCESS2, ACCESS3, DIST2},
    DIST2: {ACCESS1, ACCESS2, DIST1},
}


def _of(found: list[dict], kind: str, selection: dict | None = None) -> list[dict]:
    return [c for c in found if c["kind"] == kind and (selection is None or c["selection"] == selection)]


# ── What is suggested from what the network shows ────────────────────────────


def test_neighbors_are_suggested_with_the_number_most_devices_reach():
    found = ds.candidates(SETS, {"ties": {"links": LINKED, "ospf": {DIST1: {DIST2}, DIST2: {DIST1}}}})
    # Two of three access switches reach two distribution switches: two is asked of all three.
    [uplinks] = [c for c in _of(found, "linked_to", ACCESS["selection"]) if c["second_selection"] == {"role_id": [2]}]
    assert (uplinks["family"], uplinks["params"]) == ("neighbors", {"min_links": 2})
    assert uplinks["name"] == "Access: links to at least 2 of Distribution"
    # The two distribution switches, as OSPF neighbors of each other.
    [ospf] = _of(found, "routing_neighbors")
    assert ospf["params"] == {"protocol": "ospf", "min_neighbors": 1}
    assert ospf["selection"] == ospf["second_selection"] == DISTRIBUTION["selection"]
    assert ospf["name"] == "Distribution: OSPF neighbors with at least 1 of its own devices"
    # A set of one device shows no pattern, and no BGP session was read.
    assert _of(found, "linked_to", FIREWALLS["selection"]) == []
    assert all(c["params"].get("protocol") != "bgp" for c in found)
    # Half of a set is not most of it: nothing is asked of the other half.
    half = {ACCESS1: {DIST1}, ACCESS2: {DIST1}, DIST1: {ACCESS1, ACCESS2}}
    two = [{**ACCESS, "hosts": [ACCESS1, ACCESS2, ACCESS3, 7]}, DISTRIBUTION]
    assert _of(ds.candidates(two, {"ties": {"links": half}}), "linked_to", ACCESS["selection"]) == []


def test_pairs_are_suggested_where_most_devices_of_a_set_have_a_partner():
    found = ds.candidates(SETS, {"paired": {FW: True, DIST1: True, DIST2: False}})
    [healthy] = _of(found, "pair_health")
    assert (healthy["family"], healthy["selection"], healthy["second_selection"]) == (
        "pairs",
        FIREWALLS["selection"],
        None,
    )
    # One of the two distribution switches is not most of them.
    assert _of(found, "pair_health", DISTRIBUTION["selection"]) == []
    # The check that finds its pairs itself is always proposed, on every device.
    [alike] = _of(ds.candidates([], {}), "pair_alike")
    assert (alike["family"], alike["selection"]) == ("pairs", {"all": True})


def test_roots_are_suggested_for_the_set_that_holds_most_of_them():
    owners = {10: {DIST1}, 20: {DIST2}, 30: {ACCESS3}}
    [roots] = _of(ds.candidates(SETS, {"root_owners": owners}), "root_in_set")
    assert (roots["family"], roots["selection"], roots["second_selection"]) == (
        "roots",
        DISTRIBUTION["selection"],
        {"all": True},
    )
    assert roots["params"] == {} and roots["name"] == "Distribution: holds the spanning tree root of every VLAN"
    # Roots spread evenly over two sets say nothing about which is meant.
    assert _of(ds.candidates(SETS, {"root_owners": {10: {DIST1}, 30: {ACCESS3}}}), "root_in_set") == []
    assert _of(ds.candidates(SETS, {}), "root_in_set") == []


def test_every_link_setting_that_is_compared_is_suggested():
    found = [c for c in ds.candidates([], {}) if c["family"] == "links"]
    assert [c["kind"] for c in found] == list(dl.KINDS)
    assert all(c["selection"] == {"all": True} and c["second_selection"] is None for c in found)
    assert found[0]["name"] == "Both ends of a link have the same speed and duplex"
    # The families come in one order, and every proposal is a kind a check can have.
    everything = ds.candidates(SETS, {"ties": {"links": LINKED}, "paired": {FW: True}, "root_owners": {10: {DIST1}}})
    assert list(dict.fromkeys(c["family"] for c in everything)) == list(ds.FAMILIES)
    for candidate in everything:
        assert candidate["kind"] in dcr.EVALUATED and len(candidate["name"]) <= ds.NAME_MAX
        # What is proposed holds no expected value for one device: only settings of the kind.
        dcr.dc.clean_params(candidate["kind"], candidate["params"])


def test_the_number_most_reach_and_how_a_suggestion_stands():
    assert [ds.reached_by_most(counts) for counts in ([], [2], [2, 1], [2, 2, 1], [2, 2, 1, 1], [0, 0, 3])] == [
        0,
        2,
        1,
        2,
        1,
        0,
    ]
    assert ds.standing({"pass": 11, "fail": 1, "not_read": 2}, "link") == (
        "Holds now for 11 of 14 links; 1 already differs; 2 could not be read"
    )
    assert ds.standing({"pass": 1}, "VLAN") == "Holds now for 1 of 1 VLAN"


def test_a_suggestion_is_named_by_what_it_asks_not_by_the_number_counted():
    first, second = ACCESS["selection"], DISTRIBUTION["selection"]
    key = ds.suggestion_key("linked_to", {"min_links": 2}, first, second)
    assert len(key) == 32 and key == ds.suggestion_key("linked_to", {"min_links": 3}, first, second)
    assert key != ds.suggestion_key("linked_to", {"min_links": 2}, second, first)
    assert key != ds.suggestion_key("routing_neighbors", {"min_neighbors": 2, "protocol": "ospf"}, first, second)
    ospf = ds.suggestion_key("routing_neighbors", {"min_neighbors": 2, "protocol": "ospf"}, first, second)
    assert ospf != ds.suggestion_key("routing_neighbors", {"min_neighbors": 2, "protocol": "bgp"}, first, second)
    # The order of the settings does not matter.
    assert ds.suggestion_key("link_vlans", {"one_end": False, "require_defined": True}, {"all": True}, None) == (
        ds.suggestion_key("link_vlans", {"require_defined": True, "one_end": False}, {"all": True}, None)
    )


def _capture(state: dict, at: datetime = FRESH, status: str = "ok") -> dict:
    """A ``routing_state_captures`` row that holds ``state``."""
    return {"status": status, "reason": "", "truncated": False, "state_json": json.dumps(state), "checked_at": at}


def test_what_is_read_from_the_stored_state():
    hosts = {
        DIST1: {"hostname": "dist-01", "ip_address": "192.0.2.11"},
        DIST2: {"hostname": "dist-02", "ip_address": "192.0.2.12"},
        FW: {"hostname": "fw-01", "ip_address": "198.51.100.11"},
    }
    full = {"running": True, "neighbors": [{"address": "192.0.2.12", "id": "", "state": "FULL"}]}
    waiting = {"running": True, "neighbors": [{"address": "192.0.2.11", "id": "", "state": "INIT"}]}
    data = {
        "hosts": hosts,
        "states": {
            DIST1: {"ospf": _capture(full), "pair": _capture({"paired": False})},
            DIST2: {"ospf": _capture(waiting), "pair": _capture({"paired": True}, at=OLD)},
            FW: {"pair": _capture({"paired": True, "standby_ready": True}), "ospf": _capture({}, status="failed")},
        },
    }
    # A neighbor counts when it is settled; a capture that failed gives no entry.
    assert dr.neighbors_of("ospf", data, now=NOW, max_age_hours=48) == {DIST1: {DIST2}, DIST2: set()}
    assert dr.neighbors_of("bgp", data, now=NOW, max_age_hours=48) == {}
    # A pair state read too long ago says nothing.
    assert ds.paired_devices(data, now=NOW, max_age_hours=48) == {DIST1: False, FW: True}
    # The root of a VLAN is the device that says of itself that it is.
    bridge = "24596 0000.5e00.5301"
    stp = dn.stp_roots(
        [
            {"host_id": DIST1, "vlan_id": 20, "root_bridge_id": bridge, "is_root_bridge": 1, "collected_at": FRESH},
            {"host_id": DIST2, "vlan_id": 20, "root_bridge_id": bridge, "is_root_bridge": 0, "collected_at": FRESH},
            {"host_id": DIST2, "vlan_id": 30, "root_bridge_id": "4096 0000.5e00.53ff", "collected_at": FRESH},
        ]
    )
    assert ds.root_owners(stp) == {20: {DIST1}}


# ── Through the API ──────────────────────────────────────────────────────────

BRIDGE = "24596 0000.5e00.5301"
PAIR = {
    "paired": True,
    "mode": "a-p",
    "health": "ok",
    "standby_ready": True,
    "in_sync": True,
    "units": [
        {"serial": "EXAMPLE0000000001", "name": "edge-fw1", "in_sync": True},
        {"serial": "EXAMPLE0000000002", "name": "edge-fw2", "in_sync": True},
    ],
    "monitored": [],
}


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


async def _network(t: dict[str, int]) -> None:
    """What the three devices report: dist-01 has a link to dist-02, whose
    end runs at another speed, and one to the firewall that agrees; the
    firewall is the spanning tree root of VLAN 20 and reports a partner."""
    await _link(t)
    await _link(t, far="b1", speed=10000)
    await _root(t["b1"], BRIDGE, is_root=True)
    await _root(t["a1"], BRIDGE)
    await _root(t["a2"], BRIDGE)
    await db.create_routing_state_capture(t["b1"], "pair", "ok", "", False, json.dumps(PAIR), "invented-hash")


def _suggested(client: CsrfClient) -> dict:
    got = client.get(SUGGESTIONS)
    assert got.status_code == 200, got.text
    return got.json()


def _one(listing: dict, kind: str) -> dict:
    [found] = [row for row in listing["suggestions"] if row["kind"] == kind]
    return found


def _kinds(client: CsrfClient) -> set[str]:
    return {row["kind"] for row in _suggested(client)["suggestions"]}


async def _count(table: str) -> int:
    return int(await pg_fetchval(f"SELECT COUNT(*) FROM {table}"))


def test_a_network_with_nothing_collected_suggests_nothing(admin):
    _tree(admin)
    listing = _suggested(admin)
    assert (listing["suggestions"], listing["inconsistent"], listing["rejected"]) == ([], 0, 0)
    assert listing["truncated"] is False


def test_suggestions_for_neighbors_pairs_roots_and_link_settings(admin):
    t = _tree(admin)
    asyncio.run(_network(t))
    listing = _suggested(admin)
    assert {row["family"] for row in listing["suggestions"]} == set(ds.FAMILIES)
    site_a = {"groups": [t["a"]], "include_subgroups": False}
    site_b = {"groups": [t["b"]], "include_subgroups": False}

    # Neighbors: both switches of the group have a link inside it.
    neighbors = _one(listing, "linked_to")
    assert (neighbors["family"], neighbors["params"]) == ("neighbors", {"min_links": 1})
    assert neighbors["selection"] == neighbors["second_selection"] == site_a
    assert neighbors["devices"] == "inventory group dc-site-a"
    assert neighbors["counts"] == {"pass": 2, "fail": 0, "not_read": 0} and neighbors["consistent"] is True

    # Pairs: the firewall reports a partner that is ready.
    pair = _one(listing, "pair_health")
    assert (pair["family"], pair["selection"], pair["second_selection"]) == ("pairs", site_b, None)
    assert pair["counts"]["pass"] == 1 and pair["differs"] == []
    assert _one(listing, "pair_alike")["selection"] == {"all": True}

    # Roots: the group of the device that is the root, read from every device.
    roots = _one(listing, "root_in_set")
    assert (roots["family"], roots["selection"], roots["second_selection"]) == ("roots", site_b, {"all": True})
    assert roots["second_devices"] == "every device"
    assert roots["standing"] == "Holds now for 1 of 1 VLAN"

    # Link settings: the speed of both ends, on every device.
    speed = _one(listing, "link_speed_duplex")
    assert (speed["family"], speed["selection"], speed["params"]) == ("links", {"all": True}, {"one_end": False})
    assert len({row["key"] for row in listing["suggestions"]}) == len(listing["suggestions"])

    # Nothing is stored and nothing is active: no check, no result, no decision.
    assert admin.get(API).json() == []
    for table in ("design_checks", "design_check_results", "design_check_suggestions"):
        assert asyncio.run(_count(table)) == 0
    assert _suggested(admin)["suggestions"] == listing["suggestions"]


def test_a_network_that_disagrees_with_itself_is_shown_where(admin):
    t = _tree(admin)
    asyncio.run(_network(t))
    listing = _suggested(admin)
    speed = _one(listing, "link_speed_duplex")
    # One of the two links agrees, so the check is suggested; the other is named.
    assert speed["counts"] == {"pass": 1, "fail": 1, "not_read": 0}
    assert speed["consistent"] is False and speed["differs_truncated"] is False
    assert speed["standing"] == "Holds now for 1 of 2 links; 1 already differs"
    [differing] = speed["differs"]
    assert differing["host_ids"] == sorted([t["a1"], t["a2"]])
    assert "Speed differs: 10000 and 1000 Mb/s" in differing["summary"]
    assert listing["inconsistent"] == sum(1 for row in listing["suggestions"] if not row["consistent"]) >= 1
    # What nothing agrees on is not suggested: no port's MTU was read.
    assert "link_mtu" not in {row["kind"] for row in listing["suggestions"]}


def test_accepting_one_suggestion_and_several_together(admin):
    t = _tree(admin)
    asyncio.run(_network(t))
    listing = _suggested(admin)
    speed, roots, pair = (_one(listing, kind) for kind in ("link_speed_duplex", "root_in_set", "pair_health"))

    # Several together, with one key that was never suggested.
    sent = {"keys": [roots["key"], pair["key"], "0" * 32]}
    done = admin.post(f"{SUGGESTIONS}/accept", json=sent)
    assert done.status_code == 200, done.text
    assert [row["key"] for row in done.json()["accepted"]] == [roots["key"], pair["key"]]
    assert done.json()["skipped"] == [{"key": "0" * 32, "reason": dsr.GONE}]
    checks = {check["kind"]: check for check in admin.get(API).json()}
    assert set(checks) == {"root_in_set", "pair_health"}
    made = checks["root_in_set"]
    assert made["id"] == done.json()["accepted"][0]["check_id"] and made["name"] == roots["name"]
    assert (made["enabled"], made["selection"], made["second_selection"]) == (True, roots["selection"], {"all": True})
    assert made["description"].startswith("Suggested from the network as it was read. Holds now for 1 of 1 VLAN")
    # An accepted suggestion is an ordinary check: it runs, and it is no longer suggested.
    assert _run(admin, made["id"])["counts"] == {"fail": 0, "not_read": 0, "excepted": 0, "pass": 1}
    assert not {"root_in_set", "pair_health"} & _kinds(admin)

    # Accepting them again creates nothing.
    again = admin.post(f"{SUGGESTIONS}/accept", json={"keys": [roots["key"], pair["key"]]})
    assert again.status_code == 200 and again.json()["accepted"] == []
    assert len(again.json()["skipped"]) == 2 and len(admin.get(API).json()) == 2

    # One by one: the check that already differs is accepted as it is, and fails at its first run.
    one = admin.post(f"{SUGGESTIONS}/accept", json={"keys": [speed["key"]]})
    assert one.status_code == 200 and [row["kind"] for row in one.json()["accepted"]] == ["link_speed_duplex"]
    ran = _run(admin, one.json()["accepted"][0]["check_id"])
    assert ran["counts"] == {"fail": 1, "not_read": 0, "excepted": 0, "pass": 1}

    # A check that asks the same, made by hand, hides the suggestion as well.
    assert "linked_to" in _kinds(admin)
    neighbors = _one(listing, "linked_to")
    by_hand = {"name": "By hand", "kind": "linked_to", "params": {"min_links": 2}}
    by_hand.update(selection=neighbors["selection"], second_selection=neighbors["second_selection"])
    assert admin.post(API, json=by_hand).status_code == 201
    assert "linked_to" not in _kinds(admin)
    # A deleted check frees its suggestion: the network still shows it.
    assert admin.delete(f"{API}/{made['id']}").status_code == 200
    assert "root_in_set" in _kinds(admin)
    for bad in ({"keys": []}, {}, {"keys": ["x"] * 51}, {"keys": [roots["key"]], "enabled": False}):
        assert admin.post(f"{SUGGESTIONS}/accept", json=bad).status_code == 422


def test_a_rejected_suggestion_does_not_come_back(admin):
    t = _tree(admin)
    asyncio.run(_network(t))
    listing = _suggested(admin)
    speed, roots = _one(listing, "link_speed_duplex"), _one(listing, "root_in_set")

    done = admin.post(f"{SUGGESTIONS}/reject", json={"keys": [speed["key"], roots["key"]]})
    assert done.status_code == 200, done.text
    assert {row["key"] for row in done.json()["rejected"]} == {speed["key"], roots["key"]} and not done.json()[
        "skipped"
    ]
    after = _suggested(admin)
    assert after["rejected"] == 2 and not {"link_speed_duplex", "root_in_set"} & {
        r["kind"] for r in after["suggestions"]
    }
    # The other suggestions are still offered, and no check was made.
    assert {"linked_to", "pair_health"} <= {row["kind"] for row in after["suggestions"]}
    assert admin.get(API).json() == []

    # The network changes and still shows it: the far end is repaired, then breaks again.
    asyncio.run(_far_speed(t["a2"], 10000))
    assert "link_speed_duplex" not in _kinds(admin)
    asyncio.run(_far_speed(t["a2"], 100))
    assert "link_speed_duplex" not in _kinds(admin)
    # It cannot be accepted while it is rejected, and rejecting it again changes nothing.
    refused = admin.post(f"{SUGGESTIONS}/accept", json={"keys": [speed["key"]]})
    assert refused.status_code == 200 and refused.json()["accepted"] == [] and admin.get(API).json() == []
    assert admin.post(f"{SUGGESTIONS}/reject", json={"keys": [speed["key"]]}).json()["rejected"] == []

    # The rejected list says what was rejected and by whom.
    rejected = {row["key"]: row for row in admin.get(f"{SUGGESTIONS}/rejected").json()}
    assert set(rejected) == {speed["key"], roots["key"]}
    assert (rejected[speed["key"]]["name"], rejected[speed["key"]]["kind"]) == (speed["name"], "link_speed_duplex")
    assert rejected[roots["key"]]["selection"] == roots["selection"] and rejected[roots["key"]]["rejected_by"]

    # Taken off the list, it is offered again.
    assert admin.delete(f"{SUGGESTIONS}/rejected/{speed['key']}").status_code == 200
    assert admin.delete(f"{SUGGESTIONS}/rejected/{speed['key']}").status_code == 404
    back = _suggested(admin)
    assert back["rejected"] == 1 and _one(back, "link_speed_duplex")["key"] == speed["key"]
    assert "root_in_set" not in {row["kind"] for row in back["suggestions"]}


def test_two_users_on_one_suggestion_and_the_limit_of_checks(admin):
    _tree(admin)
    fields = dcr.DesignCheckBody(name="Same MTU", kind="link_mtu", selection={"all": True}).model_dump()
    fields["params"] = {"one_end": False}
    question = {"kind": "link_mtu", "params": fields["params"], "selection": {"all": True}, "second_selection": None}
    item = {"key": "a" * 32, "name": "Same MTU", "kind": "link_mtu", "question": question, "fields": fields}
    other = {**item, "key": "b" * 32, "name": "Same MTU again"}

    # More than fit: none is created, and nothing is decided.
    assert asyncio.run(db.accept_design_check_suggestions([item, other], "first", max_checks=1)) is None
    assert asyncio.run(_count("design_checks")) == 0 and asyncio.run(_count("design_check_suggestions")) == 0
    # The first of two users creates the check; the second creates nothing.
    created = asyncio.run(db.accept_design_check_suggestions([item], "first", max_checks=5))
    assert list(created) == [item["key"]]
    assert asyncio.run(db.accept_design_check_suggestions([item], "second", max_checks=5)) == {}
    assert asyncio.run(db.reject_design_check_suggestions([item], "second")) == []
    [check] = asyncio.run(db.list_design_checks())
    assert (check["id"], check["name"], check["created_by"]) == (created[item["key"]], "Same MTU", "first")
    [row] = asyncio.run(db.list_design_check_suggestions())
    assert (row["decision"], row["check_id"], row["question"]) == (db.ACCEPTED, check["id"], question)
    # Someone rejected it first: accepting it afterwards creates nothing.
    assert asyncio.run(db.reject_design_check_suggestions([other], "second")) == [other["key"]]
    assert asyncio.run(db.accept_design_check_suggestions([other], "first", max_checks=5)) == {}
    assert asyncio.run(_count("design_checks")) == 1
    # The decision of an accepted suggestion goes with its check.
    assert asyncio.run(db.delete_design_check(check["id"]))
    assert [r["suggestion_key"] for r in asyncio.run(db.list_design_check_suggestions())] == [other["key"]]
    assert asyncio.run(db.offer_design_check_suggestion(item["key"])) is False
    assert asyncio.run(db.offer_design_check_suggestion(other["key"])) is True


def test_who_may_see_accept_and_reject_suggestions(admin):
    t = _tree(admin)
    asyncio.run(_network(t))
    key = _one(_suggested(admin), "root_in_set")["key"]
    assert (
        admin.post(f"{SUGGESTIONS}/reject", json={"keys": [_one(_suggested(admin), "pair_health")["key"]]}).status_code
        == 200
    )
    rejected = admin.get(f"{SUGGESTIONS}/rejected").json()[0]["key"]

    assert user_client(admin, "ds-none", features=["inventory"]).get(SUGGESTIONS).status_code == 403
    # Read only: the suggestions can be read, none accepted or rejected.
    reader = user_client(admin, "ds-reader", features=["monitoring"])
    assert "root_in_set" in _kinds(reader) and reader.get(f"{SUGGESTIONS}/rejected").status_code == 200
    # A suggestion covers devices by a filter over every device: not for a limited account.
    limited = user_client(admin, "ds-limited", features=["monitoring", "monitoring.write"], write_groups=[t["a"]])
    assert limited.get(SUGGESTIONS).status_code == 403 and limited.get(f"{SUGGESTIONS}/rejected").status_code == 403
    for client in (reader, limited):
        for refused in (
            client.post(f"{SUGGESTIONS}/accept", json={"keys": [key]}),
            client.post(f"{SUGGESTIONS}/reject", json={"keys": [key]}),
            client.delete(f"{SUGGESTIONS}/rejected/{rejected}"),
        ):
            assert refused.status_code == 403, refused.text
    assert admin.get(API).json() == [] and asyncio.run(_count("design_check_suggestions")) == 1
    # Modify on monitoring is enough: a suggestion sends nothing to a device.
    writer = user_client(admin, "ds-writer", features=["monitoring", "monitoring.write"])
    done = writer.post(f"{SUGGESTIONS}/accept", json={"keys": [key]})
    assert done.status_code == 200 and len(done.json()["accepted"]) == 1
    assert [check["kind"] for check in admin.get(API).json()] == ["root_in_set"]
    assert "netcontrol.routes.design_suggestions:router" in object_scope.SCOPE_ENFORCED_ROUTERS
