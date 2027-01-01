"""Design checks of what redundancy should look like
(``netcontrol/design_redundancy.py``): which device is active and which is
standby, the intended spanning tree root of a VLAN, a healthy partner for a
device of a pair, both members of a pair configured alike, and a minimum
number of links. Each kind is judged on a pass, a failure and a missing
reading. The gateway and pair captures are read from invented command output
by the parsers the collection uses. Every name, address and serial number is
invented."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from netcontrol import design_checks as dc, design_redundancy as dn, routing_state as rs

from test_design_routing import _records

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
FRESH = NOW - timedelta(hours=1)
OLD = NOW - timedelta(days=10)

IOS, FORTIOS = "cisco_xe", "fortinet"
DIST1, DIST2, ACCESS, FW = 1, 2, 3, 4
HOSTS = {
    DIST1: {"hostname": "dist-01", "device_type": IOS, "software_version": "17.9.4", "model": "C9500-24Y4C"},
    DIST2: {"hostname": "dist-02", "device_type": IOS, "software_version": "17.9.4", "model": "C9500-24Y4C"},
    ACCESS: {"hostname": "access-07", "device_type": IOS, "software_version": "17.9.4", "model": "C9300-48P"},
    FW: {"hostname": "fw-01", "device_type": FORTIOS, "software_version": "7.4.4", "model": "FortiGate-100F"},
}
VIP = "192.0.2.254"
SECOND_VIP = "192.0.2.126"
NEVER_GATEWAY = "gateway groups never collected"
STALE = "last read 10 days ago"


# ── Invented command output and stored rows ──────────────────────────────────


def _group(state: str, address: str = VIP, vlan: int = 20) -> str:
    """One group as ``show standby`` or ``show vrrp`` prints it."""
    return (
        f"Vlan{vlan} - Group {vlan}\n"
        f"  State is {state}\n"
        f"  Virtual IP address is {address}\n"
        "  Preemption enabled\n"
        "  Priority 110 (configured 110)\n"
    )


def _row(device_type: str, kind: str, answers: dict[str, str], at: datetime = FRESH) -> dict:
    """The ``routing_state_captures`` row of ``kind`` of a device that
    answers ``answers``."""
    record = _records(device_type, answers)[kind]
    assert record is not None
    return {
        "status": record["status"],
        "reason": record["reason"],
        "truncated": record["truncated"],
        "state_json": rs.state_json(record),
        "checked_at": at,
    }


def _gateway(*groups: str, command: str = "show standby", at: datetime = FRESH) -> dict:
    return {"gateway": _row(IOS, "gateway", {command: "".join(groups)}, at)}


def _not_on_platform(kind: str) -> dict:
    """The capture of a device whose platform has no reader for ``kind``."""
    row = {"status": "unknown", "reason": rs.NOT_ON_PLATFORM, "truncated": False, "state_json": "{}"}
    return {kind: {**row, "checked_at": FRESH}}


def _ha(
    *,
    mode: str = "HA A-P",
    health: str | None = "OK",
    second_sync: str | None = "in-sync",
    second_port: str = "up",
) -> str:
    """What a FortiOS firewall answers to ``get system ha status``: a pair
    of fw-01a and fw-01b. ``health`` None: no health line; ``second_sync``
    None: no configuration status."""
    lines = [] if health is None else [f"HA Health Status: {health}"]
    lines += ["Model: FortiGate-100F", f"Mode: {mode}", "Group: 0"]
    if mode == "Standalone":
        return "\n".join(lines) + "\n"
    if second_sync is not None:
        lines += [
            "Configuration Status:",
            "    FG100FTK00000001(updated 3 seconds ago): in-sync",
            f"    FG100FTK00000002(updated 2 seconds ago): {second_sync}",
        ]
    lines += [
        "MONDEV stats:",
        "    FG100FTK00000001(updated 3 seconds ago):",
        "        port1: physical/1000auto, up, rx-bytes/packets/dropped/errors=100/10/0/0, tx=100/10/0/0",
        "    FG100FTK00000002(updated 2 seconds ago):",
        f"        port1: physical/1000auto, {second_port}, rx-bytes/packets/dropped/errors=100/10/0/0, tx=100/10/0/0",
        "Primary     : fw-01a          , FG100FTK00000001, HA cluster index = 0",
        "Secondary   : fw-01b          , FG100FTK00000002, HA cluster index = 1",
    ]
    return "\n".join(lines) + "\n"


def _pair(at: datetime = FRESH, **settings) -> dict:
    return {"pair": _row(FORTIOS, "pair", {"get system ha status": _ha(**settings)}, at)}


# Invented bridge identifiers: a priority and an address of the documentation range.
BRIDGE = {DIST1: "24596 0000.5e00.5301", DIST2: "28692 0000.5e00.5302", ACCESS: "32788 0000.5e00.5307"}
STRANGER = "4116 0000.5e00.53ff"


def _stp(host: int, root: str, *, vlan: int = 20, at: datetime = FRESH) -> dict:
    """What ``host`` reports as the root of ``vlan``; it is the root itself
    when ``root`` is its own bridge."""
    return {
        "host_id": host,
        "vlan_id": vlan,
        "root_bridge_id": root,
        "is_root_bridge": int(BRIDGE.get(host) == root),
        "collected_at": at,
    }


def _link(source: int, target: int | None, at: datetime = FRESH) -> dict:
    return {"source_host_id": source, "target_host_id": target, "discovered_at": at}


def _judge(kind: str, data: dict, first: list[int], second: list[int] | None = None, **params) -> list[dict]:
    full = {"hosts": HOSTS, **data, "stp": dn.stp_roots(data.get("stp_rows") or [])}
    selections = {"first": first, "second": second}
    return dn.evaluate(kind, dc.clean_params(kind, params), selections, full, now=NOW, max_age_hours=48)


def _one(kind: str, data: dict, first: list[int], second: list[int] | None = None, **params) -> dict:
    results = _judge(kind, data, first, second, **params)
    assert len(results) == 1, results
    return results[0]


def _reasons(result: dict) -> str:
    return " ".join(end["reason"] for end in result["values"]["ends"])


def test_every_kind_has_a_judge_and_can_be_chosen():
    assert set(dn.KINDS) == {*dc.REDUNDANCY_KINDS, "root_in_set", "linked_to"}
    assert dn.captures("gateway_active", {}) == ("gateway",) and dn.captures("pair_health", {}) == ("pair",)
    assert dn.captures("pair_alike", {}) == ("gateway", "pair")
    assert dn.captures("root_in_set", {}) == () and dn.captures("linked_to", {}) == ()
    with pytest.raises(KeyError):
        dn.evaluate("gateway_group", {}, {}, {}, now=NOW, max_age_hours=48)


# ── Which device is active and which is standby ──────────────────────────────

_ELECTIONS = [
    pytest.param("show standby", "Active", "Standby", id="hsrp"),
    pytest.param("show vrrp", "Master", "Backup", id="vrrp"),
]


@pytest.mark.parametrize(("command", "active", "standby"), _ELECTIONS)
def test_the_device_meant_to_be_active_is_active_and_the_other_standby(command, active, standby):
    states = {DIST1: _gateway(_group(active), command=command), DIST2: _gateway(_group(standby), command=command)}
    result = _one("gateway_active", {"states": states}, [DIST1], [DIST2])
    assert (result["result"], result["subject_key"], result["subject_kind"]) == ("pass", f"gateway:{VIP}", "address")
    assert result["host_ids"] == [DIST1, DIST2]
    assert result["summary"] == f"{VIP}: dist-01 active, dist-02 standby"
    assert [end["value"] for end in result["values"]["ends"]] == [
        {"meant": "active", "state": active},
        {"meant": "standby", "state": standby},
    ]


@pytest.mark.parametrize(("command", "active", "standby"), _ELECTIONS)
def test_the_wrong_device_active_fails_and_names_both(command, active, standby):
    states = {DIST1: _gateway(_group(standby), command=command), DIST2: _gateway(_group(active), command=command)}
    result = _one("gateway_active", {"states": states}, [DIST1], [DIST2])
    assert result["result"] == "fail"
    assert result["difference"] == f"active:{DIST1}:{standby.lower()};standby:{DIST2}:{active.lower()}"
    assert f"dist-01 is meant to be active for {VIP} and reads {standby}" in result["summary"]
    assert f"dist-02 is meant to be standby for {VIP} and reads {active}" in result["summary"]


def test_a_gateway_with_no_standby_fails_once_every_device_was_read():
    states = {DIST1: _gateway(_group("Active")), DIST2: _gateway()}
    result = _one("gateway_active", {"states": states}, [DIST1], [DIST2])
    assert (result["result"], result["difference"]) == ("fail", "standby:none")
    assert result["summary"] == f"None of the devices meant to be standby holds {VIP}"
    # A standby that only listens is no standby either.
    states[DIST2] = _gateway(_group("Listen"))
    result = _one("gateway_active", {"states": states}, [DIST1], [DIST2])
    assert result["result"] == "fail" and "dist-02 only listen" in result["summary"]


@pytest.mark.parametrize(
    ("capture", "why"),
    [
        pytest.param({}, NEVER_GATEWAY, id="never-collected"),
        pytest.param(_gateway(_group("Standby"), at=OLD), STALE, id="too-old"),
        pytest.param(_not_on_platform("gateway"), rs.NOT_ON_PLATFORM, id="not-on-platform"),
    ],
)
def test_a_standby_that_could_not_be_read_is_neither_pass_nor_fail(capture, why):
    states = {DIST1: _gateway(_group("Active")), DIST2: capture}
    result = _one("gateway_active", {"states": states}, [DIST1], [DIST2])
    assert result["result"] == "not_read" and result["host_ids"] == [DIST1, DIST2]
    assert result["summary"].startswith("dist-02: ") and why in result["summary"]
    assert result["difference"] == ""


def test_a_standby_that_reads_active_fails_whatever_the_unread_device_holds():
    # dist-01 was never read: it has a result of its own, and decides nothing here.
    results = _judge("gateway_active", {"states": {DIST2: _gateway(_group("Active"))}}, [DIST1], [DIST2])
    by_key = {result["subject_key"]: result for result in results}
    assert set(by_key) == {f"gateway:{VIP}", f"gateway:device:{DIST1}"}
    assert by_key[f"gateway:{VIP}"]["result"] == "fail" and by_key[f"gateway:{VIP}"]["host_ids"] == [DIST2]
    alone = by_key[f"gateway:device:{DIST1}"]
    assert alone["result"] == "not_read" and NEVER_GATEWAY in alone["summary"]


# ── The intended spanning tree root ──────────────────────────────────────────


def test_the_intended_root_of_a_vlan_passes():
    rows = [_stp(DIST1, BRIDGE[DIST1]), _stp(DIST2, BRIDGE[DIST1]), _stp(ACCESS, BRIDGE[DIST1])]
    result = _one("root_in_set", {"stp_rows": rows}, [DIST1], [DIST2, ACCESS])
    assert (result["result"], result["subject_key"], result["subject_kind"]) == ("pass", "root:20", "vlan")
    assert result["summary"] == "The root of VLAN 20 is dist-01" and result["host_ids"] == [DIST2, ACCESS]
    assert [end["value"] for end in result["values"]["ends"]] == [BRIDGE[DIST1], BRIDGE[DIST1]]


def test_another_device_as_root_fails_and_names_it():
    rows = [_stp(DIST1, BRIDGE[ACCESS]), _stp(DIST2, BRIDGE[ACCESS]), _stp(ACCESS, BRIDGE[ACCESS])]
    result = _one("root_in_set", {"stp_rows": rows}, [DIST1], [DIST2, ACCESS])
    assert (result["result"], result["difference"]) == ("fail", f"root:20:{ACCESS}")
    assert result["summary"] == "The root of VLAN 20 is access-07, which is not in the selection"
    # A root that is no device read here, with the intended root read: a failure that says so.
    rows = [_stp(DIST1, STRANGER), _stp(DIST2, STRANGER)]
    result = _one("root_in_set", {"stp_rows": rows}, [DIST1], [DIST2])
    assert (
        result["result"] == "fail"
        and f"the bridge {STRANGER}, which is none of the devices chosen" in result["summary"]
    )


def test_each_vlan_has_a_result_of_its_own():
    rows = [
        _stp(DIST1, BRIDGE[DIST1]),
        _stp(ACCESS, BRIDGE[DIST1]),
        _stp(DIST1, BRIDGE[DIST2], vlan=30),
        _stp(DIST2, BRIDGE[DIST2], vlan=30),
        _stp(ACCESS, BRIDGE[DIST2], vlan=30),
    ]
    results = _judge("root_in_set", {"stp_rows": rows}, [DIST1], [DIST2, ACCESS])
    assert {result["subject_key"]: result["result"] for result in results} == {"root:20": "pass", "root:30": "fail"}
    # Only the VLANs named are judged, and a VLAN no device reports is not read.
    named = _judge("root_in_set", {"stp_rows": rows}, [DIST1], [DIST2, ACCESS], vlans=[20, 40])
    assert {result["subject_key"]: result["result"] for result in named} == {"root:20": "pass", "root:40": "not_read"}
    assert named[1]["summary"] == "No device read reports VLAN 40"


def test_a_root_that_could_not_be_read_is_neither_pass_nor_fail():
    agreed = [_stp(DIST1, BRIDGE[DIST1]), _stp(DIST2, BRIDGE[DIST1])]
    # A device whose spanning tree was never collected.
    result = _one("root_in_set", {"stp_rows": agreed}, [DIST1], [DIST2, ACCESS])
    assert result["result"] == "not_read" and result["summary"].startswith("access-07: its spanning tree was never")
    # A reading that is too old.
    stale = [*agreed, _stp(ACCESS, BRIDGE[DIST1], at=OLD)]
    result = _one("root_in_set", {"stp_rows": stale}, [DIST1], [DIST2, ACCESS])
    assert result["result"] == "not_read" and STALE in result["summary"]
    # The root is no device read, and the intended root was never read: it could be the root.
    result = _one("root_in_set", {"stp_rows": [_stp(DIST2, STRANGER)]}, [DIST1], [DIST2])
    assert result["result"] == "not_read" and result["host_ids"] == [DIST1, DIST2]
    assert result["summary"].startswith("dist-01: its spanning tree was never collected")
    # Nothing collected at all: the device has a result of its own.
    result = _one("root_in_set", {}, [DIST1], [ACCESS])
    assert (result["result"], result["subject_key"]) == ("not_read", f"root:device:{ACCESS}")


# ── A healthy partner ────────────────────────────────────────────────────────


def test_a_device_with_a_ready_partner_passes():
    result = _one("pair_health", {"states": {FW: _pair()}}, [FW])
    assert (result["result"], result["subject_key"], result["subject_kind"]) == ("pass", f"pair:{FW}", "device")
    assert result["summary"] == "fw-01 has a partner that is ready (fw-01a, fw-01b)"
    value = result["values"]["ends"][0]["value"]
    assert value["paired"] is True and value["mode"] == "active-passive" and value["units"] == ["fw-01a", "fw-01b"]


@pytest.mark.parametrize(
    ("settings", "difference", "says"),
    [
        pytest.param({"mode": "Standalone"}, "pair:alone", "fw-01 has no partner: it runs standalone", id="alone"),
        pytest.param({"health": "WARNING"}, "pair:not_ready", "The partner of fw-01 is not ready", id="not-ready"),
        pytest.param(
            {"second_port": "down"}, "pair:down:FG100FTK00000002:port1", "port1 of fw-01b is down", id="port-down"
        ),
    ],
)
def test_a_device_without_a_healthy_partner_fails(settings, difference, says):
    result = _one("pair_health", {"states": {FW: _pair(**settings)}}, [FW])
    assert (result["result"], result["difference"]) == ("fail", difference)
    assert says in result["summary"]


@pytest.mark.parametrize(
    ("host", "capture", "why"),
    [
        pytest.param(FW, {}, "pair state never collected", id="never-collected"),
        pytest.param(FW, _pair(at=OLD), STALE, id="too-old"),
        pytest.param(DIST1, _not_on_platform("pair"), rs.NOT_ON_PLATFORM, id="not-on-platform"),
        pytest.param(FW, _pair(health=None), "the health of its pair was not read", id="no-health"),
    ],
)
def test_a_partner_that_could_not_be_read_is_neither_pass_nor_fail(host, capture, why):
    result = _one("pair_health", {"states": {host: capture}}, [host])
    assert result["result"] == "not_read" and why in result["summary"] and result["difference"] == ""


# ── Both members of a pair configured alike ──────────────────────────────────

_EVERYTHING = ["gateways", "vlans", "version", "model"]


def _pair_of_switches() -> dict:
    return {DIST1: _gateway(_group("Active")), DIST2: _gateway(_group("Standby"))}


def test_two_members_configured_alike_pass():
    # access-07 holds no virtual address: it is in no pair.
    states = {**_pair_of_switches(), ACCESS: _gateway()}
    data = {"states": states, "vlans": {DIST1: {10, 20}, DIST2: {10, 20}}}
    result = _one("pair_alike", data, [DIST1, DIST2, ACCESS], compare=_EVERYTHING)
    assert (result["result"], result["subject_key"], result["subject_kind"]) == (
        "pass",
        f"alike:{DIST1}|{DIST2}",
        "pair",
    )
    assert result["summary"] == "dist-01 and dist-02 are configured alike"
    assert result["values"]["ends"][0]["value"] == {
        "gateways": [VIP],
        "vlans": "10,20",
        "version": "17.9.4",
        "model": "C9500-24Y4C",
    }


def test_two_members_that_differ_fail_and_say_where():
    # A virtual address and a VLAN that only one member has.
    states = {DIST1: _gateway(_group("Active"), _group("Active", SECOND_VIP, 30)), DIST2: _gateway(_group("Standby"))}
    data = {"states": states, "vlans": {DIST1: {10, 20, 30}, DIST2: {10, 20}}}
    result = _one("pair_alike", data, [DIST1, DIST2])
    assert result["result"] == "fail"
    assert result["difference"] == f"gateway:{DIST1}:{SECOND_VIP};vlans:{DIST1}:30"
    assert f"{SECOND_VIP} is held by dist-01 only" in result["summary"]
    assert "VLAN 30 is defined on dist-01 only" in result["summary"]
    # What is not asked for is not compared.
    assert _one("pair_alike", data, [DIST1, DIST2], compare=["model"])["result"] == "pass"
    # The software version, between two devices that are alike in the rest.
    hosts = {**HOSTS, DIST2: {**HOSTS[DIST2], "software_version": "17.6.5"}}
    data = {"hosts": hosts, "states": _pair_of_switches()}
    result = _one("pair_alike", data, [DIST1, DIST2], compare=["version"])
    assert (result["result"], result["difference"]) == ("fail", "version:17.9.4|17.6.5")
    assert result["summary"] == "Software version differs: dist-01 has 17.9.4, dist-02 has 17.6.5"


def test_a_member_that_could_not_be_read_is_neither_pass_nor_fail():
    # The VLANs of one member were never collected.
    data = {"states": _pair_of_switches(), "vlans": {DIST1: {10, 20}}}
    result = _one("pair_alike", data, [DIST1, DIST2])
    assert result["result"] == "not_read" and result["summary"].startswith("dist-02: its VLANs were never collected")
    # The gateway groups of one member were never collected: which pair it is in is not known.
    result = _one("pair_alike", {"states": {DIST1: _gateway(_group("Active"))}}, [DIST1, DIST2])
    assert (result["result"], result["subject_key"]) == ("not_read", f"alike:device:{DIST2}")
    assert NEVER_GATEWAY in result["summary"]
    # A reading that is too old, and a software version that was not read.
    states = {DIST1: _gateway(_group("Active")), DIST2: _gateway(_group("Standby"), at=OLD)}
    result = _one("pair_alike", {"states": states}, [DIST1, DIST2])
    assert result["result"] == "not_read" and STALE in result["summary"]
    hosts = {**HOSTS, DIST2: {**HOSTS[DIST2], "software_version": ""}}
    data = {"hosts": hosts, "states": _pair_of_switches()}
    result = _one("pair_alike", data, [DIST1, DIST2], compare=["version"])
    assert result["result"] == "not_read" and "its software version was not read" in result["summary"]


def test_the_units_of_a_firewall_pair_in_and_out_of_sync():
    result = _one("pair_alike", {"states": {FW: _pair()}}, [FW])
    assert (result["result"], result["subject_key"], result["subject_kind"]) == ("pass", f"alike:unit:{FW}", "device")
    assert result["summary"] == "The units of fw-01's pair are in sync"
    result = _one("pair_alike", {"states": {FW: _pair(second_sync="out-of-sync")}}, [FW])
    assert (result["result"], result["difference"]) == ("fail", "sync:fw-01b")
    assert result["summary"] == "The units of fw-01's pair are not in sync: fw-01b"
    # Whether the units are in sync was not printed, and a pair never collected.
    result = _one("pair_alike", {"states": {FW: _pair(second_sync=None)}}, [FW])
    assert result["result"] == "not_read" and "in sync was not read" in result["summary"]
    result = _one("pair_alike", {}, [FW])
    assert (result["result"], result["subject_key"]) == ("not_read", f"alike:device:{FW}")


# ── A minimum number of links ────────────────────────────────────────────────


def test_a_device_with_the_links_it_needs_passes():
    links = [_link(ACCESS, DIST1), _link(ACCESS, DIST2), _link(ACCESS, None)]
    result = _one("linked_to", {"links": links}, [ACCESS], [DIST1, DIST2])
    assert (result["result"], result["subject_key"], result["subject_kind"]) == ("pass", f"linked:{ACCESS}", "device")
    assert result["summary"] == "access-07 has links to dist-01 and dist-02"
    assert result["host_ids"] == [DIST1, DIST2, ACCESS]
    assert result["values"]["ends"][0]["value"] == {"links": 2, "needed": 2}
    # Links only the other side reports are links too.
    far = [_link(DIST1, ACCESS), _link(DIST2, ACCESS)]
    assert _one("linked_to", {"links": far}, [ACCESS], [DIST1, DIST2])["result"] == "pass"


def test_a_device_with_too_few_links_fails_and_says_how_many():
    # Two links to one device are one device linked to.
    links = [_link(ACCESS, DIST1), _link(ACCESS, DIST1), _link(ACCESS, FW)]
    result = _one("linked_to", {"links": links}, [ACCESS], [DIST1, DIST2])
    assert (result["result"], result["difference"]) == ("fail", "links:1of2")
    assert result["summary"] == "access-07 has links to 1 of the 2 devices needed (dist-01 only)"
    # A link that was not seen for longer than the check accepts is not counted.
    links = [_link(ACCESS, DIST1), _link(ACCESS, DIST2, OLD)]
    assert _one("linked_to", {"links": links}, [ACCESS], [DIST1, DIST2])["result"] == "fail"
    # The number needed is a setting.
    assert _one("linked_to", {"links": links}, [ACCESS], [DIST1, DIST2], min_links=1)["result"] == "pass"


@pytest.mark.parametrize(
    ("links", "why"),
    [
        pytest.param([], "its neighbors were never collected", id="never-collected"),
        pytest.param(
            [_link(ACCESS, DIST1, OLD), _link(ACCESS, DIST2, OLD)], f"its neighbors were {STALE}", id="too-old"
        ),
        # One link is known from the other side; the device's own table could hold the second.
        pytest.param([_link(DIST1, ACCESS)], "its neighbors were never collected", id="one-side-only"),
    ],
)
def test_links_that_could_not_be_read_are_neither_pass_nor_fail(links, why):
    result = _one("linked_to", {"links": links}, [ACCESS], [DIST1, DIST2])
    assert result["result"] == "not_read" and why in result["summary"] and result["difference"] == ""
