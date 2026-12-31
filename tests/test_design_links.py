"""Design checks that compare the two ends of a link: speed, duplex, MTU,
the VLANs carried, the native VLAN, port channel members and the routing
neighbor. For each, a match and a mismatch; and an end that could not be
read, which is neither. Every name and address is invented."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from netcontrol import design_links as dl

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
FRESH = NOW - timedelta(hours=1)
OLD = NOW - timedelta(days=10)
HOSTS = {1: {"hostname": "dist-01"}, 2: {"hostname": "access-07"}}
# One link, reported by both devices, each spelling the ports its own way.
LINKS = [
    {
        "source_host_id": 1,
        "source_interface": "TenGigabitEthernet1/0/1",
        "target_host_id": 2,
        "target_interface": "Te1/1/1",
    },
    {"source_host_id": 2, "source_interface": "Te1/1/1", "target_host_id": 1, "target_interface": "Te1/0/1"},
]
KEY = "link:1:te1/0/1|2:te1/1/1"


def _port(name: str, **values) -> dict:
    row = {
        "name": name,
        "speed_mbps": 10000,
        "duplex": "full",
        "mtu": 9000,
        "access_vlan": 0,
        "trunk_vlans": "10,20,30",
        "native_vlan": 99,
        "collected_at": FRESH,
    }
    return {**row, **values}


def _ports(first: dict, second: dict | None) -> dict:
    """The port tables of both ends; a ``name`` in the values renames the port."""
    ports = {1: dl.port_table([_port(**{"name": "Te1/0/1", **first})])}
    if second is not None:
        ports[2] = dl.port_table([_port(**{"name": "Te1/1/1", **second})])
    return {"hosts": HOSTS, "ports": ports}


def _capture(kind: str, state: dict | None, **row) -> dict:
    stored = {"status": "ok", "reason": "", "truncated": 0, "checked_at": FRESH, "state_json": json.dumps(state or {})}
    return {kind: {**stored, **row}}


def _states(first: dict, second: dict) -> dict:
    return {"hosts": HOSTS, "states": {1: first, 2: second}}


def _judge(kind: str, data: dict, **params) -> list[dict]:
    subjects = dl.link_subjects(LINKS, [1, 2])
    assert [subject["key"] for subject in subjects] == [KEY]
    return dl.evaluate(kind, params, subjects, data, now=NOW, max_age_hours=48)


def _one(kind: str, data: dict, **params) -> dict:
    [result] = _judge(kind, data, **params)
    # Every result names both devices and both ports.
    assert result["subject_key"] == KEY and result["subject_kind"] == "link" and result["host_ids"] == [1, 2]
    first, second = result["values"]["ends"]
    assert (first["host_id"], first["device"], first["port"]) == (1, "dist-01", "TenGigabitEthernet1/0/1")
    assert (second["host_id"], second["device"], second["port"]) == (2, "access-07", "Te1/1/1")
    return result


def _values(result: dict) -> list:
    return [end["value"] for end in result["values"]["ends"]]


# ── The link ─────────────────────────────────────────────────────────────────


def test_a_link_reported_from_both_sides_is_one_subject():
    [subject] = dl.link_subjects(LINKS, [1, 2])
    assert subject["key"] == KEY
    # Each port is named as its own device prints it.
    assert [(end["host_id"], end["port"]) for end in subject["ends"]] == [
        (1, "TenGigabitEthernet1/0/1"),
        (2, "Te1/1/1"),
    ]
    # Reported from one side only, it is the same subject.
    assert [s["key"] for s in dl.link_subjects(LINKS[1:], [1, 2])] == [KEY]


def test_which_links_a_selection_covers():
    assert dl.link_subjects(LINKS, [1]) == []
    assert [s["key"] for s in dl.link_subjects(LINKS, [1], one_end=True)] == [KEY]
    assert dl.link_subjects(LINKS, [3], one_end=True) == []
    # A neighbor that is no inventory device, a row that names no port and a
    # device that sees itself are no link to compare.
    rows = [
        {"source_host_id": 1, "source_interface": "Te1/0/2", "target_host_id": None, "target_interface": "Te1/1/2"},
        {"source_host_id": 1, "source_interface": "Te1/0/3", "target_host_id": 2, "target_interface": ""},
        {"source_host_id": 1, "source_interface": "Te1/0/4", "target_host_id": 1, "target_interface": "Te1/0/5"},
    ]
    assert dl.link_subjects(rows, [1, 2]) == []


def test_vlan_ranges():
    assert dl.vlan_ranges({30, 10, 20, 21, 22}) == "10,20-22,30" and dl.vlan_ranges([]) == ""


# ── Speed, duplex, MTU, VLANs, native VLAN ───────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "first", "second", "says", "values"),
    [
        (
            "link_speed_duplex",
            {},
            {},
            "Both ends read 10000 Mb/s, full duplex",
            [{"speed_mbps": 10000, "duplex": "full"}] * 2,
        ),
        ("link_mtu", {}, {}, "Both ends read an MTU of 9000", [{"mtu": 9000}] * 2),
        ("link_vlans", {}, {}, "Both ends allow VLANs 10,20,30", [{"mode": "trunk", "vlans": "10,20,30"}] * 2),
        (
            "link_vlans",
            {"trunk_vlans": "", "access_vlan": 10},
            {"trunk_vlans": "", "access_vlan": 10},
            "Both ends are access ports in VLAN 10",
            [{"mode": "access", "vlan": 10}] * 2,
        ),
        ("link_native_vlan", {}, {}, "Both ends have the native VLAN 99", [{"native_vlan": 99}] * 2),
    ],
)
def test_two_ends_that_match_pass(kind, first, second, says, values):
    result = _one(kind, _ports(first, second))
    assert (result["result"], result["summary"], result["difference"]) == ("pass", says, "")
    assert _values(result) == values
    assert all(end["read_at"] == "2026-12-30T11:00:00Z" and end["reason"] == "" for end in result["values"]["ends"])


@pytest.mark.parametrize(
    ("kind", "first", "second", "says", "difference"),
    [
        ("link_speed_duplex", {}, {"speed_mbps": 1000}, "Speed differs: 10000 and 1000 Mb/s", "speed:10000|1000"),
        ("link_speed_duplex", {}, {"duplex": "half"}, "Duplex differs: full and half", "duplex:full|half"),
        ("link_mtu", {}, {"mtu": 1500}, "MTU differs: 9000 and 1500", "mtu:9000|1500"),
        ("link_vlans", {}, {"trunk_vlans": "10,30"}, "VLAN 20 is allowed on dist-01 only", "allowed:1:20"),
        (
            "link_vlans",
            {"trunk_vlans": "10"},
            {"trunk_vlans": "10,20-22"},
            "VLANs 20-22 are allowed on access-07 only",
            "allowed:2:20-22",
        ),
        (
            "link_vlans",
            {"trunk_vlans": "", "access_vlan": 10},
            {"trunk_vlans": "", "access_vlan": 20},
            "Access VLAN differs: 10 and 20",
            "access:10|20",
        ),
        (
            "link_vlans",
            {},
            {"trunk_vlans": "", "access_vlan": 10},
            "dist-01 TenGigabitEthernet1/0/1 is a trunk and access-07 Te1/1/1 is an access port",
            "mode:trunk|access",
        ),
        ("link_native_vlan", {}, {"native_vlan": 1}, "Native VLAN differs: 99 and 1", "native:99|1"),
    ],
)
def test_two_ends_that_differ_fail_with_both_values(kind, first, second, says, difference):
    result = _one(kind, _ports(first, second))
    assert (result["result"], result["summary"], result["difference"]) == ("fail", says, difference)
    # Both values are in the result, side by side.
    one, two = _values(result)
    assert one is not None and two is not None and one != two


def test_speed_and_duplex_that_both_differ_are_one_failure():
    result = _one("link_speed_duplex", _ports({}, {"speed_mbps": 1000, "duplex": "half"}))
    assert result["result"] == "fail" and result["difference"] == "duplex:full|half;speed:10000|1000"
    assert result["summary"] == "Speed differs: 10000 and 1000 Mb/s; Duplex differs: full and half"


def test_a_vlan_defined_on_one_device_only():
    data = {**_ports({}, {}), "vlans": {1: {10, 20, 30, 40}, 2: {10, 30}}}
    # Without the option the VLAN tables are not looked at.
    assert _one("link_vlans", data)["result"] == "pass"
    result = _one("link_vlans", data, require_defined=True)
    # VLAN 40 is not carried by the link, so it is no difference.
    assert (result["result"], result["summary"]) == ("fail", "VLAN 20 is defined on dist-01 only")
    assert (
        _one("link_vlans", {**data, "vlans": {1: {10, 20, 30}, 2: {10, 20, 30}}}, require_defined=True)["result"]
        == "pass"
    )
    # A device whose VLAN table was never read: not read, never a pass.
    unread = _one("link_vlans", {**data, "vlans": {1: {10, 20, 30}}}, require_defined=True)
    assert unread["result"] == "not_read" and unread["summary"].startswith(
        "access-07: its VLAN table was never collected"
    )


def test_the_native_vlan_is_compared_between_trunks_only():
    access = {"trunk_vlans": "", "access_vlan": 10, "native_vlan": 0}
    assert _judge("link_native_vlan", _ports(access, access)) == []
    assert _judge("link_native_vlan", _ports({}, access)) == []


# ── An end that could not be read ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "second", "why"),
    [
        ("link_speed_duplex", {"speed_mbps": 0}, "the speed of Te1/1/1 was not read"),
        ("link_speed_duplex", {"duplex": ""}, "the duplex of Te1/1/1 was not read"),
        ("link_speed_duplex", {"duplex": "unknown"}, "the duplex of Te1/1/1 was not read"),
        ("link_mtu", {"mtu": 0}, "the MTU of Te1/1/1 was not read"),
        ("link_vlans", {"trunk_vlans": "", "access_vlan": 0}, "the VLAN list of Te1/1/1 was not read"),
        ("link_native_vlan", {"native_vlan": 0}, "the native VLAN of Te1/1/1 was not read"),
        ("link_native_vlan", {"trunk_vlans": "", "access_vlan": 0}, "the VLAN list of Te1/1/1 was not read"),
        # Read, but longer ago than the check accepts.
        ("link_speed_duplex", {"collected_at": OLD}, "last read 10 days ago"),
        ("link_mtu", {"collected_at": OLD}, "last read 10 days ago"),
        ("link_vlans", {"collected_at": OLD}, "last read 10 days ago"),
        ("link_native_vlan", {"collected_at": OLD}, "last read 10 days ago"),
        # The port is not in the device's port table.
        ("link_mtu", {"name": "Te1/1/9"}, "Te1/1/1 is not in its port table"),
        # The device's ports were never collected.
        ("link_speed_duplex", None, "its ports were never collected: collect this device again"),
        ("link_mtu", None, "its ports were never collected: collect this device again"),
        ("link_vlans", None, "its ports were never collected: collect this device again"),
        ("link_native_vlan", None, "its ports were never collected: collect this device again"),
    ],
)
def test_an_end_that_could_not_be_read_is_neither_pass_nor_fail(kind, second, why):
    result = _one(kind, _ports({}, second))
    assert (result["result"], result["summary"], result["difference"]) == ("not_read", f"access-07: {why}", "")
    read, unread = result["values"]["ends"]
    # The end that was read keeps its value; the other says why it has none.
    assert read["reason"] == "" and read["value"] is not None
    assert unread["reason"] == why


def test_a_difference_already_read_fails_whatever_was_not_read():
    # The speeds differ: no duplex the second end could report would undo that.
    result = _one("link_speed_duplex", _ports({}, {"speed_mbps": 1000, "duplex": ""}))
    assert (result["result"], result["summary"]) == ("fail", "Speed differs: 10000 and 1000 Mb/s")
    # The same speed and one duplex unread: nothing is decided.
    assert _one("link_speed_duplex", _ports({}, {"duplex": ""}))["result"] == "not_read"


def test_a_port_with_two_rows_takes_each_value_from_the_newest_row_that_holds_it():
    older = _port(
        "TenGigabitEthernet1/1/1", mtu=0, native_vlan=0, trunk_vlans="", collected_at=NOW - timedelta(hours=5)
    )
    newer = _port("Te1/1/1", speed_mbps=0, duplex="", mtu=1500, collected_at=FRESH)
    table = dl.port_table([older, newer])
    assert list(table) == ["te1/1/1"]
    port = table["te1/1/1"]
    assert (port["speed_mbps"], port["duplex"], port["mtu"]) == (10000, "full", 1500)
    assert port["at"]["speed_mbps"] == older["collected_at"] and port["at"]["mtu"] == FRESH
    assert port["vlans"] == {"trunk": "10,20,30", "access": 0, "native": 99}


# ── Port channel members ─────────────────────────────────────────────────────


def _channels(port: str, other: str, *, bundled: bool | None = True, other_bundled: bool | None = True) -> dict:
    members = [{"port": port, "bundled": bundled}, {"port": other, "bundled": other_bundled}]
    return _capture("port_channel", {"channels": [{"name": "Po1", "members": members}]})


def test_port_channel_members_that_match_pass():
    result = _one("link_port_channel", _states(_channels("Te1/0/1", "Te1/0/2"), _channels("Te1/1/1", "Te1/1/2")))
    assert (result["result"], result["summary"]) == ("pass", "Both ends are in a port channel with 2 bundled members")
    assert _values(result) == [{"port_channel": "Po1", "bundled": True, "members": 2, "bundled_members": 2}] * 2
    # Neither port in a port channel is a match too.
    plain = _capture("port_channel", {"channels": []})
    result = _one("link_port_channel", _states(plain, plain))
    assert (result["result"], result["summary"]) == ("pass", "Neither end is in a port channel")


def test_port_channel_members_that_differ_fail():
    first = _channels("Te1/0/1", "Te1/0/2")
    # The link's own member is not bundled on one end.
    result = _one("link_port_channel", _states(first, _channels("Te1/1/1", "Te1/1/2", bundled=False)))
    assert result["result"] == "fail"
    assert "Te1/1/1 on access-07 is not bundled in Po1" in result["summary"]
    assert "Po1 on dist-01 has 2 bundled members, Po1 on access-07 has 1" in result["summary"]
    assert [value["bundled_members"] for value in _values(result)] == [2, 1]
    # Another member of the port channel is not bundled: the numbers differ.
    result = _one("link_port_channel", _states(first, _channels("Te1/1/1", "Te1/1/2", other_bundled=False)))
    assert (result["result"], result["difference"]) == ("fail", "bundled_members:2|1")
    # One end is in a port channel and the other in none.
    result = _one("link_port_channel", _states(first, _capture("port_channel", {"channels": []})))
    assert result["result"] == "fail"
    assert (
        result["summary"] == "TenGigabitEthernet1/0/1 on dist-01 is in Po1; Te1/1/1 on access-07 is in no port channel"
    )


def test_a_platform_that_does_not_say_which_members_are_bundled_is_compared_on_membership():
    unknown = _channels("Te1/1/1", "Te1/1/2", bundled=None, other_bundled=None)
    result = _one("link_port_channel", _states(_channels("Te1/0/1", "Te1/0/2"), unknown))
    assert (result["result"], result["summary"]) == ("pass", "Both ends are in a port channel with 2 members")
    single = _capture(
        "port_channel", {"channels": [{"name": "Po1", "members": [{"port": "Te1/1/1", "bundled": None}]}]}
    )
    result = _one("link_port_channel", _states(_channels("Te1/0/1", "Te1/0/2"), single))
    assert (result["result"], result["difference"]) == ("fail", "members:2|1")


# ── The routing neighbor ─────────────────────────────────────────────────────


def _ospf(
    port: str, address: str, peer: str, *, area: str = "0", cost: int | None = 10, state: str | None = "FULL"
) -> dict:
    neighbors = [] if state is None else [{"id": "203.0.113.9", "state": state, "address": peer, "interface": port}]
    interfaces = [
        {"name": port, "process": "1", "area": area, "address": f"{address}/30", "cost": cost, "state": "P2P"}
    ]
    return _capture("ospf", {"running": True, "processes": [], "interfaces": interfaces, "neighbors": neighbors})


_FIRST = ("TenGigabitEthernet1/0/1", "192.0.2.1", "192.0.2.2")
_SECOND = ("TenGigabitEthernet1/1/1", "192.0.2.2", "192.0.2.1")
_NO_OSPF = _capture("ospf", {"running": False, "processes": [], "interfaces": [], "neighbors": []})


def test_routing_neighbors_that_see_each_other_pass():
    result = _one("link_ospf", _states(_ospf(*_FIRST), _ospf(*_SECOND)), same_cost=True)
    assert (result["result"], result["summary"]) == ("pass", "Both ends are OSPF neighbors in area 0")
    assert _values(result) == [{"ospf": True, "area": "0", "cost": 10, "neighbor": "FULL"}] * 2
    # Two routers that are neither the designated router nor its backup stay at 2WAY.
    result = _one("link_ospf", _states(_ospf(*_FIRST, state="2WAY"), _ospf(*_SECOND, state="2WAY")))
    assert result["result"] == "pass"


@pytest.mark.parametrize(
    ("second", "params", "says", "difference"),
    [
        (
            _ospf(*_SECOND, state=None),
            {},
            "access-07 lists no OSPF neighbor on Te1/1/1 at 192.0.2.1",
            "neighbor:2:none",
        ),
        (
            _ospf(*_SECOND, state="INIT"),
            {},
            "access-07 holds its OSPF neighbor on Te1/1/1 in state INIT",
            "neighbor:2:INIT",
        ),
        # A neighbor on the port that is not the other end of the link.
        (
            _ospf("TenGigabitEthernet1/1/1", "192.0.2.2", "192.0.2.6"),
            {},
            "access-07 lists no OSPF neighbor on Te1/1/1 at 192.0.2.1",
            "neighbor:2:none",
        ),
        (_ospf(*_SECOND, area="1"), {}, "Area differs: 0 and 1", "area:0|1"),
        (_ospf(*_SECOND, cost=100), {"same_cost": True}, "Cost differs: 10 and 100", "cost:10|100"),
        (
            _NO_OSPF,
            {},
            "TenGigabitEthernet1/0/1 on dist-01 is in OSPF area 0; Te1/1/1 on access-07 is not in OSPF",
            "ospf:1",
        ),
    ],
)
def test_routing_neighbors_that_differ_fail(second, params, says, difference):
    result = _one("link_ospf", _states(_ospf(*_FIRST), second), **params)
    assert (result["result"], result["summary"], result["difference"]) == ("fail", says, difference)
    assert _values(result)[0]["area"] == "0"


def test_a_cost_is_compared_only_when_asked_and_a_link_without_ospf_is_left_out():
    assert _one("link_ospf", _states(_ospf(*_FIRST), _ospf(*_SECOND, cost=100)))["result"] == "pass"
    unread = _one("link_ospf", _states(_ospf(*_FIRST), _ospf(*_SECOND, cost=None)), same_cost=True)
    assert (unread["result"], unread["summary"]) == ("not_read", "access-07: the OSPF cost of Te1/1/1 was not read")
    assert _judge("link_ospf", _states(_NO_OSPF, _NO_OSPF)) == []


# ── A capture that could not be read ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "first", "capture", "label"),
    [
        ("link_port_channel", _channels("Te1/0/1", "Te1/0/2"), "port_channel", "port channels"),
        ("link_ospf", _ospf(*_FIRST), "ospf", "OSPF"),
    ],
)
def test_a_device_whose_state_could_not_be_read_is_neither_pass_nor_fail(kind, first, capture, label):
    cases = [
        ({}, f"{label} never collected: collect this device again"),
        (_capture(capture, None, status="unknown", reason="Not read on this platform"), "Not read on this platform"),
        (_capture(capture, None, status="unknown"), f"{label} could not be read on this device"),
        (
            _capture(capture, {"channels": [], "interfaces": []}, truncated=1),
            f"{label} could not be read on this device",
        ),
        (_capture(capture, {"channels": [], "interfaces": []}, checked_at=OLD), "last read 10 days ago"),
    ]
    for second, why in cases:
        result = _one(kind, _states(first, second))
        assert (result["result"], result["summary"], result["difference"]) == ("not_read", f"access-07: {why}", "")
        read, unread = result["values"]["ends"]
        assert read["value"] is not None and unread["value"] is None and unread["reason"] == why


def test_a_kind_that_compares_no_link_ends_is_not_judged_here():
    assert set(dl.KINDS) == set(dl._JUDGES)
    with pytest.raises(KeyError):
        dl.evaluate("gateway_group", {}, [], {}, now=NOW, max_age_hours=48)
