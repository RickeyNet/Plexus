"""Design checks of what routing should look like
(``netcontrol/design_routing.py``): the neighbors a device must have, router
IDs used once, AS numbers and areas that agree, the preferred and the backup
path to a network, and the default route. Each kind is judged on a pass, a
failure and a missing reading, with a Cisco IOS XE router and a Fortinet
FortiOS firewall whose command output is read by the parsers the collection
uses. Every name, address and command output is invented."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from netcontrol import design_routing as dr, routing_state as rs

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
FRESH = NOW - timedelta(hours=1)
OLD = NOW - timedelta(days=10)

IOS, FORTIOS = "cisco_xe", "fortinet"
# The two devices judged, a router of each platform, and two cores.
EDGE, FW, CORE1, CORE2 = 1, 2, 3, 4
HOSTS = {
    EDGE: {"hostname": "edge-01", "device_type": IOS},
    FW: {"hostname": "fw-01", "device_type": FORTIOS},
    CORE1: {"hostname": "core-01", "device_type": IOS},
    CORE2: {"hostname": "core-02", "device_type": IOS},
}
ADDRESS = {EDGE: "198.51.100.1", FW: "198.51.100.2", CORE1: "198.51.100.3", CORE2: "198.51.100.4"}
ROUTER_ID = {EDGE: "192.0.2.1", FW: "192.0.2.2"}
AS = {EDGE: "64496", FW: "64500"}
ADDRESSES = {host: {address} for host, address in ADDRESS.items()}
OTHER = {EDGE: FW, FW: EDGE}
NETWORK = "203.0.113.0/24"
JUDGED = [pytest.param(EDGE, id="cisco-ios-xe"), pytest.param(FW, id="fortinet-fortios")]


# ── Invented command output ──────────────────────────────────────────────────


def _ospf_answers(
    host: int, *, router_id: str = "", area: str = "0", neighbor_state: str | None = "FULL/BDR", neighbor: str = ""
) -> dict[str, str]:
    """What ``host`` answers about OSPF: one interface on 198.51.100.0/24 in
    ``area`` and, unless ``neighbor_state`` is None, the other device as its
    neighbor at ``neighbor`` (the other device's address)."""
    router_id = router_id or ROUTER_ID[host]
    other = OTHER[host]
    row = ""
    if neighbor_state is not None:
        row = f"{ROUTER_ID[other]:<15}   1   {neighbor_state:<15} 00:00:33    {neighbor or ADDRESS[other]:<15} "
    head = "Neighbor ID     Pri   State           Dead Time   Address         Interface\n"
    if HOSTS[host]["device_type"] == IOS:
        return {
            "show ip ospf interface brief": (
                "Interface    PID   Area            IP Address/Mask    Cost  State Nbrs F/C\n"
                f"Gi0/0/0      1     {area:<15} {ADDRESS[host]}/24    10    DR    1/1\n"
            ),
            "show ip ospf neighbor": head + (row + "GigabitEthernet0/0/0\n" if row else ""),
            "show ip ospf database router": (
                f"            OSPF Router with ID ({router_id}) (Process ID 1)\n\n"
                f"                Router Link States (Area {area})\n"
            ),
        }
    return {
        "get router info ospf interface": (
            "port1 is up, line protocol is up\n"
            f"  Internet Address {ADDRESS[host]}/24, Area {area}, MTU 1500\n"
            f"  Process ID 0, VRF 0, Router ID {router_id}, Network Type BROADCAST, Cost: 10\n"
            "  Transmit Delay is 1 sec, State DR, Priority 1\n"
        ),
        "get router info ospf neighbor": "OSPF process 0, VRF 0:\n" + head + (row + "port1\n" if row else ""),
        "get router info ospf database router lsa": (
            f"       OSPF Router with ID ({router_id})\n\n                Router Link States (Area {area})\n"
        ),
    }


def _bgp_row(status: str, network: str, hop: str, metric: str, pref: str, weight: str, path: str) -> str:
    return f"{status:<5}{network:<17}{hop:<20}{metric:>6} {pref:>6} {weight:>6} {path}"


def _bgp_answers(
    host: int,
    *,
    router_id: str = "",
    peers: dict[str, str] | None = None,
    state: str = "",
    paths: tuple[str, ...] = (),
) -> dict[str, str]:
    """What ``host`` answers about BGP. ``peers``: peer address -> the AS it
    expects there (default: the other device at its own AS); ``state``: the
    state of its sessions when they are not established; ``paths``: the next
    hops of its paths to ``NETWORK``, the best first."""
    router_id = router_id or ROUTER_ID[host]
    if peers is None:
        peers = {ADDRESS[OTHER[host]]: AS[OTHER[host]]}
    summary = (
        f"BGP router identifier {router_id}, local AS number {AS[host]}\n"
        "BGP table version is 12, main routing table version 12\n"
        f"{1 if paths else 0} network entries using 248 bytes of memory\n\n"
        "Neighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd\n"
    )
    neighbors = ""
    for peer, remote_as in peers.items():
        summary += f"{peer:<15} 4 {remote_as:>12}      50      51       12    0    0 00:40:00 {state or '2':>8}\n"
        neighbors += (
            f"BGP neighbor is {peer},  remote AS {remote_as}, external link\n"
            f"  BGP state = {state or 'Established'}\n"
            f"Local host: {ADDRESS[host]}, Local port: 179\n\n"
        )
    table = ""
    if paths:
        rows = [_bgp_row("", "Network", "Next Hop", "Metric", "LocPrf", "Weight", "Path")]
        rows.append(_bgp_row(" *>", NETWORK, paths[0], "0", "200", "0", "64510 i"))
        rows += [_bgp_row(" * ", "", hop, "0", "100", "0", "64511 i") for hop in paths[1:]]
        table = "\n".join(["BGP table version is 12, local router ID is " + router_id, "", *rows, ""])
    if HOSTS[host]["device_type"] == IOS:
        return {
            "show bgp ipv4 unicast summary": summary,
            "show bgp ipv4 unicast neighbors": neighbors,
            "show bgp ipv4 unicast": table,
        }
    return {
        "get router info bgp summary": summary,
        "get router info bgp neighbors": neighbors,
        "get router info bgp network": table,
    }


def _routes(host: int, hop: str | None, *, default: bool = True, bgp_default: bool = False) -> str:
    """The route table ``host`` prints: a default route through the other
    device (static, or learned from BGP), its connected network and, unless
    ``hop`` is None, a BGP route to ``NETWORK`` through ``hop``."""
    far = ADDRESS[OTHER[host]]
    if HOSTS[host]["device_type"] == IOS:
        lines = [f"Gateway of last resort is {far} to network 0.0.0.0", ""]
        if default:
            lines.append(
                f"B*    0.0.0.0/0 [20/0] via {far}, 1w2d" if bgp_default else f"S*    0.0.0.0/0 [1/0] via {far}"
            )
        lines.append("C        198.51.100.0/24 is directly connected, GigabitEthernet0/0/0")
        if hop:
            lines.append(f"B     {NETWORK} [20/0] via {hop}, 1w2d")
        return "\n".join(lines) + "\n"
    lines = [
        "Codes: K - kernel, C - connected, S - static, R - RIP, B - BGP",
        "       O - OSPF, IA - OSPF inter area",
        "       * - candidate default",
        "",
        "Routing table for VRF=0",
    ]
    if default:
        lines.append(
            f"B*      0.0.0.0/0 [20/0] via {far}, port1, 01:02:03, [1/0]"
            if bgp_default
            else f"S*      0.0.0.0/0 [10/0] via {far}, port1, [1/0]"
        )
    if hop:
        lines.append(f"B       {NETWORK} [20/0] via {hop}, port1, 01:02:03, [1/0]")
    lines.append("C       198.51.100.0/24 is directly connected, port1")
    return "\n".join(lines) + "\n"


# ── From command output to what an evaluation reads ──────────────────────────


def _records(device_type: str, answers: dict[str, str]) -> dict[str, dict | None]:
    """The routing state the collection parses from a device that answers
    ``answers`` and prints nothing for any other command."""
    outputs: dict[str, tuple[str, str]] = {}
    for _round in range(rs.MAX_ROUNDS):
        due = rs.next_commands(device_type, outputs)
        if not due:
            break
        for command in due:
            outputs[command] = (answers.get(command, ""), "")
    return rs.parse(device_type, outputs)


def _capture(host: int, kind: str, answers: dict[str, str], *, at: datetime = FRESH, device_type: str = "") -> dict:
    """The ``routing_state_captures`` row of ``kind`` stored for ``host``."""
    record = _records(device_type or HOSTS[host]["device_type"], answers)[kind]
    assert record is not None
    return {
        "status": record["status"],
        "reason": record["reason"],
        "truncated": record["truncated"],
        "state_json": rs.state_json(record),
        "checked_at": at,
    }


def _ospf(host: int, **settings) -> dict:
    return {"ospf": _capture(host, "ospf", _ospf_answers(host, **settings))}


def _bgp(host: int, **settings) -> dict:
    return {"bgp": _capture(host, "bgp", _bgp_answers(host, **settings))}


def _not_on_platform(host: int, kind: str) -> dict:
    """The capture of a device whose platform has no reader for ``kind``."""
    return {kind: _capture(host, kind, {}, device_type="cisco_nxos")}


def _snapshot(text: str, *, captured: datetime = FRESH, checked: datetime | None = None) -> dict:
    return {"routes_text": text, "captured_at": captured, "checked_at": checked}


def _judge(
    kind: str, data: dict, first: list[int], second: list[int] | None = None, backup=None, **params
) -> list[dict]:
    hosts = data.get("hosts") or HOSTS
    full = {
        "hosts": hosts,
        "addresses": ADDRESSES,
        **data,
        "routes": dr.route_tables(data.get("snapshots") or {}, hosts),
    }
    selections = {"first": first, "second": second, "backup": backup}
    return dr.evaluate(kind, params, selections, full, now=NOW, max_age_hours=48)


def _one(kind: str, data: dict, first: list[int], second: list[int] | None = None, backup=None, **params) -> dict:
    results = _judge(kind, data, first, second, backup, **params)
    assert len(results) == 1, results
    return results[0]


def _reasons(result: dict) -> str:
    return " ".join(end["reason"] for end in result["values"]["ends"])


def test_every_kind_has_a_judge_and_names_its_captures():
    assert set(dr.KINDS) == set(dr._JUDGES)
    assert dr.captures("routing_neighbors", {"protocol": "bgp"}) == ("bgp",)
    assert dr.captures("unique_router_id", {"protocol": "ospf"}) == ("ospf",)
    assert dr.captures("route_path", {"backup_via": None}) == ()
    assert dr.captures("route_path", {"backup_via": {"all": True}}) == ("bgp",)
    assert dr.captures("default_route", {}) == ()
    with pytest.raises(KeyError):
        dr.evaluate("link_mtu", {}, {"first": [EDGE]}, {}, now=NOW, max_age_hours=48)


# ── The neighbors a device must have ─────────────────────────────────────────

_PROTOCOLS = [("ospf", _ospf, "OSPF"), ("bgp", _bgp, "BGP")]
_NEIGHBOR_CASES = [
    pytest.param(host, protocol, capture, label, id=f"{HOSTS[host]['device_type']}-{protocol}")
    for host in (EDGE, FW)
    for protocol, capture, label in _PROTOCOLS
]


@pytest.mark.parametrize(("host", "protocol", "capture", "label"), _NEIGHBOR_CASES)
def test_a_device_with_the_neighbor_it_must_have_passes(host, protocol, capture, label):
    other = OTHER[host]
    result = _one("routing_neighbors", {"states": {host: capture(host)}}, [host], [other], protocol=protocol)
    assert (result["subject_key"], result["subject_kind"], result["result"]) == (f"neighbors:{host}", "device", "pass")
    assert result["host_ids"] == sorted([host, other]) and result["difference"] == ""
    assert result["summary"] == f"{HOSTS[host]['hostname']} holds {label} neighbors: {HOSTS[other]['hostname']}"
    mine, theirs = result["values"]["ends"]
    assert mine["device"] == HOSTS[host]["hostname"] and mine["value"]["neighbors"] == [HOSTS[other]["hostname"]]
    assert theirs["device"] == HOSTS[other]["hostname"] and theirs["value"].upper() in ("FULL", "ESTABLISHED")


@pytest.mark.parametrize(("host", "protocol", "capture", "label"), _NEIGHBOR_CASES)
def test_a_device_without_the_neighbor_it_must_have_fails_and_names_it(host, protocol, capture, label):
    other = OTHER[host]
    name, far = HOSTS[host]["hostname"], HOSTS[other]["hostname"]
    # The neighbor is listed but not up.
    waiting = {"neighbor_state": "INIT/DROTHER"} if protocol == "ospf" else {"state": "Idle"}
    held = "INIT" if protocol == "ospf" else "Idle"
    result = _one("routing_neighbors", {"states": {host: capture(host, **waiting)}}, [host], [other], protocol=protocol)
    assert result["result"] == "fail" and result["difference"] == f"neighbors:{protocol}:{other}"
    assert result["summary"] == f"{name} holds no {label} neighbor with {far} ({far} is held in state {held})"
    # The neighbor is not listed at all.
    gone = {"neighbor_state": None} if protocol == "ospf" else {"peers": {}}
    result = _one("routing_neighbors", {"states": {host: capture(host, **gone)}}, [host], [other], protocol=protocol)
    assert (result["result"], result["summary"]) == ("fail", f"{name} holds no {label} neighbor with {far}")
    # The device does not run the protocol: it answers nothing about it.
    silent = {protocol: _capture(host, protocol, {})}
    result = _one("routing_neighbors", {"states": {host: silent}}, [host], [other], protocol=protocol)
    assert (result["result"], result["summary"]) == ("fail", f"{name} does not run {label}")


@pytest.mark.parametrize(("host", "protocol", "capture", "label"), _NEIGHBOR_CASES)
def test_neighbors_that_could_not_be_read_are_neither_pass_nor_fail(host, protocol, capture, label):
    other = OTHER[host]
    # Never collected, read too long ago, and a platform with no reader.
    result = _one("routing_neighbors", {"states": {}}, [host], [other], protocol=protocol)
    assert result["result"] == "not_read" and f"{label} never collected" in result["summary"]
    stale = {protocol: {**capture(host)[protocol], "checked_at": OLD}}
    result = _one("routing_neighbors", {"states": {host: stale}}, [host], [other], protocol=protocol)
    assert result["result"] == "not_read" and "last read 10 days ago" in result["summary"]
    states = {host: _not_on_platform(host, protocol)}
    result = _one("routing_neighbors", {"states": states}, [host], [other], protocol=protocol)
    assert result["result"] == "not_read" and rs.NOT_ON_PLATFORM in result["summary"]
    # A neighbor is up, but the addresses of the device it must be were never
    # collected: it may be that device, so nothing is decided.
    data = {"states": {host: capture(host)}, "addresses": {host: {ADDRESS[host]}}}
    result = _one("routing_neighbors", data, [host], [other], protocol=protocol)
    assert result["result"] == "not_read" and "could not be tied to a device" in result["summary"]
    assert f"the addresses of {HOSTS[other]['hostname']} were never collected" in result["summary"]
    # With its addresses known and none of them the neighbor's, it fails.
    data["addresses"] = {host: {ADDRESS[host]}, other: {"198.51.100.99"}}
    assert _one("routing_neighbors", data, [host], [other], protocol=protocol)["result"] == "fail"


def test_a_number_of_neighbors_among_a_role():
    states = {EDGE: _ospf(EDGE)}
    enough = _one("routing_neighbors", {"states": states}, [EDGE], [FW, CORE1], protocol="ospf", min_neighbors=1)
    assert enough["result"] == "pass" and enough["host_ids"] == [EDGE, FW]
    short = _one("routing_neighbors", {"states": states}, [EDGE], [FW, CORE1], protocol="ospf", min_neighbors=2)
    assert short["result"] == "fail" and short["difference"] == "neighbors:ospf:1of2"
    assert short["summary"] == "edge-01 holds 1 of 2 OSPF neighbors among the 2 devices chosen"
    # A device is not its own neighbor: alone in both selections, nothing is compared.
    alone = _one("routing_neighbors", {"states": states}, [EDGE], [EDGE], protocol="ospf")
    assert alone["result"] == "not_read" and alone["summary"].startswith("Nothing to compare")


# ── Router IDs ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("protocol", "capture", "label"), _PROTOCOLS)
def test_router_ids_used_once_pass(protocol, capture, label):
    states = {EDGE: capture(EDGE), FW: capture(FW)}
    result = _one("unique_router_id", {"states": states}, [EDGE, FW], protocol=protocol)
    assert (result["subject_key"], result["subject_kind"], result["result"]) == (f"router_id:{protocol}", "set", "pass")
    assert result["summary"] == f"2 devices, each with its own {label} router ID"
    assert [(end["device"], end["value"]) for end in result["values"]["ends"]] == [
        ("edge-01", "192.0.2.1"),
        ("fw-01", "192.0.2.2"),
    ]


@pytest.mark.parametrize(("protocol", "capture", "label"), _PROTOCOLS)
def test_a_router_id_used_twice_fails_and_names_both_devices(protocol, capture, label):
    states = {EDGE: capture(EDGE), FW: capture(FW, router_id="192.0.2.1")}
    result = _one("unique_router_id", {"states": states}, [EDGE, FW], protocol=protocol)
    assert result["result"] == "fail" and result["difference"] == "router_id:192.0.2.1:1|2"
    assert result["summary"] == f"edge-01 and fw-01 both use {label} router ID 192.0.2.1"
    # What was read already decides it: a third device not read changes nothing.
    result = _one("unique_router_id", {"states": states}, [EDGE, FW, CORE1], protocol=protocol)
    assert result["result"] == "fail" and result["host_ids"] == [EDGE, FW, CORE1]


@pytest.mark.parametrize(("protocol", "capture", "label"), _PROTOCOLS)
@pytest.mark.parametrize(("read", "unread"), [(EDGE, FW), (FW, EDGE)])
def test_a_router_id_that_could_not_be_read_is_neither_pass_nor_fail(protocol, capture, label, read, unread):
    name = HOSTS[unread]["hostname"]
    result = _one("unique_router_id", {"states": {read: capture(read)}}, [EDGE, FW], protocol=protocol)
    assert (
        result["result"] == "not_read"
        and result["summary"] == f"{name}: {label} never collected: collect this device again"
    )
    states = {read: capture(read), unread: _not_on_platform(unread, protocol)}
    result = _one("unique_router_id", {"states": states}, [EDGE, FW], protocol=protocol)
    assert result["result"] == "not_read" and result["summary"] == f"{name}: {rs.NOT_ON_PLATFORM}"
    # A device that does not run the protocol has no router ID to compare.
    states = {read: capture(read), unread: {protocol: _capture(unread, protocol, {})}}
    result = _one("unique_router_id", {"states": states}, [EDGE, FW], protocol=protocol)
    assert result["result"] == "not_read" and result["summary"].startswith("Nothing to compare")


# ── AS numbers that agree ────────────────────────────────────────────────────


def test_a_bgp_session_whose_as_numbers_agree_passes():
    result = _one("bgp_session", {"states": {EDGE: _bgp(EDGE), FW: _bgp(FW)}}, [EDGE, FW])
    assert (result["subject_key"], result["subject_kind"], result["result"]) == ("bgp:1|2", "pair", "pass")
    assert result["summary"] == "edge-01 (AS 64496) and fw-01 (AS 64500) hold an established BGP session"
    edge, fw = result["values"]["ends"]
    assert edge["value"] == {
        "local_as": "64496",
        "sessions": [{"peer": "198.51.100.2", "remote_as": "64500", "state": "Established"}],
    }
    assert fw["value"]["sessions"] == [{"peer": "198.51.100.1", "remote_as": "64496", "state": "Established"}]


@pytest.mark.parametrize(("wrong", "right"), [(EDGE, FW), (FW, EDGE)])
def test_a_bgp_session_whose_as_numbers_differ_fails_and_names_both(wrong, right):
    mistaken = _bgp(wrong, peers={ADDRESS[right]: "64999"})
    result = _one("bgp_session", {"states": {wrong: mistaken, right: _bgp(right)}}, [EDGE, FW])
    name, far = HOSTS[wrong]["hostname"], HOSTS[right]["hostname"]
    assert result["result"] == "fail" and result["difference"] == f"as:{wrong}:64999|{AS[right]}"
    assert result["summary"] == f"{name} expects AS 64999, {far} is AS {AS[right]}"
    # A session one end holds down, and one the other end does not list.
    down = _one("bgp_session", {"states": {wrong: _bgp(wrong, state="Idle"), right: _bgp(right)}}, [EDGE, FW])
    assert down["result"] == "fail" and down["difference"] == f"state:{wrong}:Idle"
    assert down["summary"] == f"{name} holds its BGP session to {far} ({ADDRESS[right]}) in state Idle"
    unlisted = _one("bgp_session", {"states": {wrong: _bgp(wrong, peers={}), right: _bgp(right)}}, [EDGE, FW])
    assert (unlisted["result"], unlisted["summary"]) == ("fail", f"{name} lists no BGP session to {far}")


@pytest.mark.parametrize(("read", "unread"), [(EDGE, FW), (FW, EDGE)])
def test_a_bgp_session_with_one_end_not_read_is_neither_pass_nor_fail(read, unread):
    name = HOSTS[unread]["hostname"]
    result = _one("bgp_session", {"states": {read: _bgp(read)}}, [EDGE, FW])
    assert (result["subject_key"], result["result"]) == ("bgp:1|2", "not_read")
    assert result["summary"] == f"{name}: BGP never collected: collect this device again"
    stale = {"bgp": {**_bgp(unread)["bgp"], "checked_at": OLD}}
    result = _one("bgp_session", {"states": {read: _bgp(read), unread: stale}}, [EDGE, FW])
    assert result["result"] == "not_read" and result["summary"] == f"{name}: last read 10 days ago"
    # What the end that was read says already decides a failure.
    result = _one("bgp_session", {"states": {read: _bgp(read, state="Idle")}}, [EDGE, FW])
    assert result["result"] == "fail" and result["difference"] == f"state:{read}:Idle"
    # A device not read that no other device names still has no passing session.
    [result] = _judge("bgp_session", {"states": {unread: _not_on_platform(unread, "bgp")}}, [unread])
    assert (result["subject_key"], result["result"]) == (f"bgp:{unread}", "not_read")
    assert rs.NOT_ON_PLATFORM in result["summary"]


# ── Areas that agree ─────────────────────────────────────────────────────────


def test_ospf_interfaces_of_one_network_in_one_area_pass():
    # One platform prints the area as 0, the other as 0.0.0.0: one area.
    states = {EDGE: _ospf(EDGE, area="0"), FW: _ospf(FW, area="0.0.0.0")}
    result = _one("ospf_area", {"states": states}, [EDGE, FW])
    assert (result["subject_key"], result["subject_kind"]) == ("ospf_area:198.51.100.0/24", "network")
    assert result["result"] == "pass" and result["host_ids"] == [EDGE, FW]
    assert result["summary"] == "Every OSPF interface on 198.51.100.0/24 is in area 0.0.0.0"
    assert [(end["device"], end["port"], end["value"]) for end in result["values"]["ends"]] == [
        ("edge-01", "Gi0/0/0", "0.0.0.0"),
        ("fw-01", "port1", "0.0.0.0"),
    ]


@pytest.mark.parametrize(("moved", "area"), [(EDGE, "1"), (FW, "0.0.0.1")])
def test_ospf_interfaces_of_one_network_in_two_areas_fail(moved, area):
    states = {EDGE: _ospf(EDGE), FW: _ospf(FW)}
    states[moved] = _ospf(moved, area=area)
    result = _one("ospf_area", {"states": states}, [EDGE, FW])
    assert result["result"] == "fail" and result["difference"] == "area:0.0.0.0|0.0.0.1"
    areas = {host: "0.0.0.1" if host == moved else "0.0.0.0" for host in (EDGE, FW)}
    assert result["summary"] == (
        f"On 198.51.100.0/24, edge-01 Gi0/0/0 is in area {areas[EDGE]}, fw-01 port1 is in area {areas[FW]}"
    )


@pytest.mark.parametrize(("read", "unread"), [(EDGE, FW), (FW, EDGE)])
def test_an_area_that_could_not_be_read_is_neither_pass_nor_fail(read, unread):
    name = HOSTS[unread]["hostname"]
    # The network of the device that was read has one interface known: no pass.
    [result] = _judge("ospf_area", {"states": {read: _ospf(read)}}, [EDGE, FW])
    assert (result["subject_key"], result["subject_kind"]) == (f"ospf_area:device:{unread}", "device")
    assert result["result"] == "not_read" and result["host_ids"] == [unread]
    assert result["summary"] == f"{name}: OSPF never collected: collect this device again"
    states = {read: _ospf(read), unread: _not_on_platform(unread, "ospf")}
    [result] = _judge("ospf_area", {"states": states}, [EDGE, FW])
    assert result["result"] == "not_read" and result["summary"] == f"{name}: {rs.NOT_ON_PLATFORM}"


# ── The preferred and the backup path to a network ───────────────────────────


@pytest.mark.parametrize("host", JUDGED)
def test_a_route_through_a_device_of_the_preferred_path_passes(host):
    name = HOSTS[host]["hostname"]
    data = {"snapshots": {host: _snapshot(_routes(host, ADDRESS[CORE1]))}}
    result = _one("route_path", data, [host], [CORE1], network=NETWORK)
    assert (result["subject_key"], result["subject_kind"], result["result"]) == (f"route_path:{host}", "device", "pass")
    assert result["summary"] == f"{name} reaches {NETWORK} through core-01" and result["host_ids"] == sorted(
        [host, CORE1]
    )
    mine, through = result["values"]["ends"]
    assert mine["value"]["next_hops"] == [ADDRESS[CORE1]] and mine["value"]["protocol"] == "BGP"
    assert (through["device"], through["value"]) == ("core-01", "preferred")
    # A table that last changed long ago and was read again an hour ago is a recent reading.
    data = {"snapshots": {host: _snapshot(_routes(host, ADDRESS[CORE1]), captured=OLD, checked=FRESH)}}
    assert _one("route_path", data, [host], [CORE1], network=NETWORK)["result"] == "pass"
    # A device of the preferred path is not judged on reaching itself.
    assert _judge("route_path", data, [host], [host, CORE1], network=NETWORK) == []


@pytest.mark.parametrize("host", JUDGED)
def test_a_route_through_another_device_fails_and_names_it(host):
    name = HOSTS[host]["hostname"]
    data = {"snapshots": {host: _snapshot(_routes(host, ADDRESS[CORE2]))}}
    result = _one("route_path", data, [host], [CORE1], network=NETWORK)
    assert result["result"] == "fail" and result["difference"] == f"path:{ADDRESS[CORE2]}"
    assert result["summary"] == (
        f"{name} reaches {NETWORK} through core-02 ({ADDRESS[CORE2]}), which is not a device of the preferred path"
    )
    assert result["host_ids"] == sorted([host, CORE2])
    # No route to the network at all.
    data = {"snapshots": {host: _snapshot(_routes(host, None))}}
    result = _one("route_path", data, [host], [CORE1], network=NETWORK)
    assert (result["result"], result["difference"]) == ("fail", "path:none")
    assert result["summary"] == f"{name} has no route to {NETWORK}"
    # The default route is a network like any other: here it goes through the other device.
    other = OTHER[host]
    assert _one("route_path", data, [host], [other], network="0.0.0.0/0")["result"] == "pass"
    assert _one("route_path", data, [host], [CORE1], network="0.0.0.0/0")["result"] == "fail"


@pytest.mark.parametrize("host", JUDGED)
def test_a_route_that_could_not_be_read_is_neither_pass_nor_fail(host):
    table = _routes(host, ADDRESS[CORE1])
    result = _one("route_path", {"snapshots": {}}, [host], [CORE1], network=NETWORK)
    assert result["result"] == "not_read" and "route table was never collected" in result["summary"]
    # Stored long ago and not read since.
    data = {"snapshots": {host: _snapshot(table, captured=OLD)}}
    result = _one("route_path", data, [host], [CORE1], network=NETWORK)
    assert result["result"] == "not_read" and "last read 10 days ago" in result["summary"]
    # The same text on a platform whose route table is not parsed.
    hosts = {**HOSTS, host: {**HOSTS[host], "device_type": "paloalto_panos"}}
    result = _one(
        "route_path", {"hosts": hosts, "snapshots": {host: _snapshot(table)}}, [host], [CORE1], network=NETWORK
    )
    assert result["result"] == "not_read" and "not read on this platform" in result["summary"]
    # The next hop belongs to no known device, and the addresses of the
    # preferred device were never collected: it may be that device.
    data = {"snapshots": {host: _snapshot(table)}, "addresses": {host: {ADDRESS[host]}}}
    result = _one("route_path", data, [host], [CORE1], network=NETWORK)
    assert result["result"] == "not_read" and "the addresses of core-01 were never collected" in result["summary"]
    # The route itself was read and is shown.
    assert result["values"]["ends"][0]["value"]["next_hops"] == [ADDRESS[CORE1]]


@pytest.mark.parametrize("host", JUDGED)
def test_the_backup_path_is_read_from_the_bgp_table(host):
    name = HOSTS[host]["hostname"]
    snapshots = {host: _snapshot(_routes(host, ADDRESS[CORE1]))}
    peers = {ADDRESS[CORE1]: "64510", ADDRESS[CORE2]: "64511"}

    def judged(paths: tuple[str, ...] | None, backup: list[int]) -> dict:
        states = {} if paths is None else {host: _bgp(host, peers=peers, paths=paths)}
        data = {"snapshots": snapshots, "states": states}
        return _one("route_path", data, [host], [CORE1], backup, network=NETWORK, backup_via={"all": True})

    # A second valid path through the backup device.
    result = judged((ADDRESS[CORE1], ADDRESS[CORE2]), [CORE2])
    assert result["result"] == "pass" and result["host_ids"] == sorted([host, CORE1, CORE2])
    assert result["summary"] == f"{name} reaches {NETWORK} through core-01, with a second path through core-02"
    assert [end["value"] for end in result["values"]["ends"][1:]] == ["preferred", "backup"]
    # Only the path in use; and a second path through a device that is not the backup.
    result = judged((ADDRESS[CORE1],), [CORE2])
    assert (result["result"], result["difference"]) == ("fail", "backup:none")
    assert result["summary"] == f"{name} holds no second path to {NETWORK}"
    result = judged((ADDRESS[CORE1], ADDRESS[CORE2]), [OTHER[host]])
    assert result["result"] == "fail" and result["difference"] == f"backup:{ADDRESS[CORE2]}"
    assert result["summary"] == (
        f"{name}'s second path to {NETWORK} goes through core-02, which is not a device of the backup path"
    )
    # The BGP table was never collected, or does not hold the network: no backup is known.
    result = judged(None, [CORE2])
    assert (
        result["result"] == "not_read" and "its backup path could not be read: BGP never collected" in result["summary"]
    )
    result = judged((), [CORE2])
    assert result["result"] == "not_read" and "a backup path is read from the BGP table" in result["summary"]
    # A preferred path that is wrong fails whatever is known of the backup.
    data = {"snapshots": {host: _snapshot(_routes(host, ADDRESS[CORE2]))}, "states": {}}
    result = _one("route_path", data, [host], [CORE1], [CORE2], network=NETWORK, backup_via={"all": True})
    assert result["result"] == "fail" and result["difference"] == f"path:{ADDRESS[CORE2]}"


# ── The default route ────────────────────────────────────────────────────────


@pytest.mark.parametrize("host", JUDGED)
def test_a_device_with_a_default_route_passes(host):
    name, far = HOSTS[host]["hostname"], ADDRESS[OTHER[host]]
    data = {"snapshots": {host: _snapshot(_routes(host, None))}}
    for learned in ("", "static"):
        result = _one("default_route", data, [host], learned=learned)
        assert (result["subject_key"], result["subject_kind"]) == (f"default_route:{host}", "device")
        assert result["result"] == "pass" and result["summary"] == f"{name} has a default route through {far}"
        assert result["values"]["ends"][0]["value"]["next_hops"] == [far]
    data = {"snapshots": {host: _snapshot(_routes(host, None, bgp_default=True))}}
    assert _one("default_route", data, [host], learned="bgp")["result"] == "pass"


@pytest.mark.parametrize("host", JUDGED)
def test_a_device_without_the_default_route_asked_for_fails(host):
    name = HOSTS[host]["hostname"]
    data = {"snapshots": {host: _snapshot(_routes(host, ADDRESS[CORE1], default=False))}}
    result = _one("default_route", data, [host], learned="")
    assert (result["result"], result["difference"]) == ("fail", "default:none")
    assert result["summary"] == f"{name} has no default route" and result["host_ids"] == [host]
    # A static default route where one learned from BGP is asked for.
    data = {"snapshots": {host: _snapshot(_routes(host, None))}}
    result = _one("default_route", data, [host], learned="bgp")
    assert result["result"] == "fail" and result["difference"].startswith("default:static")
    assert result["summary"].startswith(f"{name} learns its default route from Static") and result["summary"].endswith(
        "not from BGP"
    )


@pytest.mark.parametrize("host", JUDGED)
def test_a_default_route_that_could_not_be_read_is_neither_pass_nor_fail(host):
    name = HOSTS[host]["hostname"]
    result = _one("default_route", {"snapshots": {}}, [host], learned="")
    assert result["result"] == "not_read"
    assert result["summary"] == f"{name}: its route table was never collected: collect this device again"
    data = {"snapshots": {host: _snapshot(_routes(host, None), captured=OLD, checked=OLD)}}
    result = _one("default_route", data, [host], learned="")
    assert result["result"] == "not_read" and result["summary"] == f"{name}: last read 10 days ago"
    assert result["values"]["ends"][0]["value"] is None
    # A text that is no route table.
    data = {"snapshots": {host: _snapshot("% Invalid input detected\n")}}
    result = _one("default_route", data, [host], learned="")
    assert result["result"] == "not_read" and "was not recognised" in _reasons(result)
