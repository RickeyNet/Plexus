"""Tests for the failure simulation of a path trace
(``netcontrol.integrations.pathtrace.failure``): a flow traced as if a
device, a link or an interface were down, with static, equal-cost, OSPF and
BGP routes worked out again, a return path that breaks, and the cases the
collected data does not decide. Every network here is invented.
"""

from __future__ import annotations

import ipaddress
from copy import deepcopy
from types import SimpleNamespace

import pytest
from netcontrol.integrations.meraki.forwarding import interface, new_block, policy_set, rule
from netcontrol.integrations.pathtrace import failure
from netcontrol.integrations.pathtrace.engine import Flow, Tracer, _Arrival, _Walk
from netcontrol.integrations.pathtrace.ios_config import parse_config
from netcontrol.integrations.pathtrace.route_tables import route_entry
from netcontrol.routes.failure_simulation import parse_picks

from mcp_helpers import admin_client, user_client

WHEN = "2026-12-28 09:10:00"
SOURCE, DESTINATION = "192.0.2.50", "198.51.100.50"


def _node(host_id: int, label: str, ip: str) -> dict:
    return {"id": host_id, "label": label, "ip": ip, "in_inventory": True, "device_type": "cisco_ios"}


def _block(interfaces: dict[str, str], routes: list[dict]) -> dict:
    """A host's forwarding block: its interfaces (name -> address/length),
    their connected routes and ``routes``."""
    block = new_block()
    for name, address in interfaces.items():
        cidr = str(ipaddress.ip_interface(address).network)
        block["interfaces"].append(interface(name, "routed", ip=address.split("/")[0], cidr=cidr))
        block["routes"].append(route_entry(cidr, "connected", iface=name, source="Connected"))
    block["routes"].extend(routes)
    return block


def _static(prefix: str, hop: str) -> dict:
    return route_entry(prefix, "static", next_hop=hop, metric=0, distance=1, source="Static route")


def _learned(prefix: str, hop: str, source: str, distance: int, metric: int, name: str = "") -> dict:
    return route_entry(prefix, "dynamic", next_hop=hop, iface=name, metric=metric, distance=distance, source=source)


def _edge(edge_id: str, a: int, a_port: str, b: int, b_port: str) -> dict:
    return {
        "id": edge_id,
        "from": a,
        "to": b,
        "protocol": "cdp",
        "source_interface": a_port,
        "target_interface": b_port,
    }


def _sources(nodes: list[dict], blocks: dict[int, dict], edges: list[dict]) -> dict:
    return {
        "graph": {"nodes": nodes, "edges": edges},
        "snapshots": {},
        "clouds": {},
        "host_forwarding": blocks,
        "subnets": [],
        "placements": {},
    }


def _collected(
    hosts: list[int], configs: dict[int, str] | None = None, routing: dict[int, dict[str, dict]] | None = None
) -> failure.Collected:
    """What was read for ``hosts``: a configuration backup for those in
    ``configs``, the routing state of those in ``routing`` (kind -> data)."""
    collected = failure.Collected()
    for host in hosts:
        text = (configs or {}).get(host)
        collected.configs[host] = failure.host_config("cisco_ios", text) if text else None
        collected.routing[host] = {
            kind: {"status": "ok", "reason": "", "truncated": False, "data": data, "captured_at": WHEN}
            for kind, data in ((routing or {}).get(host) or {}).items()
        }
    return collected


def _simulate(sources: dict, picks: list[failure.Failure], collected: failure.Collected, src: int, dst: int) -> dict:
    return failure.simulate(sources, picks, collected, SOURCE, DESTINATION, source_node=src, destination_node=dst)


def _labels(direction: dict) -> list[str]:
    return [each["label"] for each in direction["hops"]]


def _link(edge_id: str) -> list[failure.Failure]:
    return [failure.Failure(failure.LINK_PICK, edge=edge_id)]


# ── Static and equal-cost routes ─────────────────────────────────────────────
#
#         LAN A - R1 --- R2 --- R4 - LAN B
#                  \---- R3 ----/

G = "GigabitEthernet0/"
SQUARE_NODES = [
    _node(1, "R1", "192.0.2.1"),
    _node(2, "R2", "203.0.113.2"),
    _node(3, "R3", "203.0.113.6"),
    _node(4, "R4", "198.51.100.1"),
]
SQUARE_EDGES = [
    _edge("r1-r2", 1, f"{G}1", 2, f"{G}0"),
    _edge("r1-r3", 1, f"{G}2", 3, f"{G}0"),
    _edge("r2-r4", 2, f"{G}1", 4, f"{G}0"),
    _edge("r3-r4", 3, f"{G}1", 4, f"{G}1"),
]
LAN_A, LAN_B = "192.0.2.0/24", "198.51.100.0/24"


def _square(*, back_through: int, both: bool = False) -> dict:
    """R1 sends ``LAN_B`` to R2 (``both``: to R2 and R3, at the same cost);
    R4 sends ``LAN_A`` back through R2 or R3 (``back_through``)."""
    out = [_static(LAN_B, "203.0.113.2")] + ([_static(LAN_B, "203.0.113.6")] if both else [])
    back = "203.0.113.9" if back_through == 2 else "203.0.113.13"
    blocks = {
        1: _block({f"{G}0": "192.0.2.1/24", f"{G}1": "203.0.113.1/30", f"{G}2": "203.0.113.5/30"}, out),
        2: _block(
            {f"{G}0": "203.0.113.2/30", f"{G}1": "203.0.113.9/30"},
            [_static(LAN_B, "203.0.113.10"), _static(LAN_A, "203.0.113.1")],
        ),
        3: _block(
            {f"{G}0": "203.0.113.6/30", f"{G}1": "203.0.113.13/30"},
            [_static(LAN_B, "203.0.113.14"), _static(LAN_A, "203.0.113.5")],
        ),
        4: _block(
            {f"{G}0": "203.0.113.10/30", f"{G}1": "203.0.113.14/30", f"{G}2": "198.51.100.1/24"}, [_static(LAN_A, back)]
        ),
    }
    return _sources(SQUARE_NODES, blocks, SQUARE_EDGES)


R1_ONE_ROUTE = f"hostname r1\nip route {LAN_B} 203.0.113.2\n"
R1_FLOATING = R1_ONE_ROUTE + f"ip route {LAN_B} 203.0.113.6 250\n"
R1_BOTH = R1_ONE_ROUTE + f"ip route {LAN_B} 203.0.113.6\n"
SQUARE_CONFIGS = {
    2: f"hostname r2\nip route {LAN_B} 203.0.113.10\nip route {LAN_A} 203.0.113.1\n",
    3: f"hostname r3\nip route {LAN_B} 203.0.113.14\nip route {LAN_A} 203.0.113.5\n",
    4: f"hostname r4\nip route {LAN_A} 203.0.113.13\n",
}


def _square_read(r1: str | None, *, back_through: int = 3) -> failure.Collected:
    configs = {**SQUARE_CONFIGS, **({1: r1} if r1 else {})}
    if back_through == 2:
        configs[4] = f"hostname r4\nip route {LAN_A} 203.0.113.9\n"
    return _collected([1, 2, 3, 4], configs)


def test_a_floating_static_route_from_the_configuration_takes_over():
    result = _simulate(_square(back_through=3), _link("r1-r2"), _square_read(R1_FLOATING), 1, 4)
    assert _labels(result["present"]["request"]) == ["R1", "R2", "R4"]
    assert result["result"] == "survives" and result["label"] == "Survives"
    assert result["request"]["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["R1", "R3", "R4"]
    # The replies never crossed the failed link.
    assert result["reply"]["result"] == "not_affected"
    assert any("distance 250, read from the configuration; not in use now" in rule for rule in result["rules"])
    assert result["failed"] == [{"kind": "link", "edge": "r1-r2", "label": "R1 to R2"}]
    assert result["notes"] == [failure.SETTLED]


def test_rerouted_request_cannot_survive_an_existing_missing_reply_route():
    sources = _square(back_through=3)
    sources["host_forwarding"][4]["routes"].pop()
    read = _collected([1, 2, 3, 4], {**SQUARE_CONFIGS, 1: R1_FLOATING, 4: "hostname r4\n"})
    result = _simulate(sources, _link("r1-r2"), read, 1, 4)
    assert _labels(result["simulated"]["request"]) == ["R1", "R3", "R4"]
    assert result["present"]["reply"] == result["simulated"]["reply"]
    assert result["present"]["reply"]["verdict"] == "unreachable"
    assert result["result"] == result["reply"]["result"] == "lost"
    assert "Replies:" in result["summary"] and "No path at R4" in result["summary"]

    unchanged = _simulate(sources, _link("r1-r3"), read, 1, 4)
    assert unchanged["result"] == "not_affected" and unchanged["simulated"] is None


def test_simulation_is_isolated_from_normal_traces_and_other_choices():
    sources = _square(back_through=3)
    before = deepcopy(sources)
    read = _square_read(R1_FLOATING)
    first = _simulate(sources, _link("r1-r2"), read, 1, 4)
    both = _simulate(sources, _link("r1-r2") + _link("r1-r3"), read, 1, 4)
    assert both["result"] == "lost"
    assert first["result"] == "survives"
    assert sources == before
    assert Tracer(**sources).trace(SOURCE, DESTINATION, source_node=1, destination_node=4) == first["present"]


def test_one_flow_on_a_large_map_only_requests_data_for_its_routes():
    sources = _square(back_through=3)
    sources["graph"]["nodes"] = [*SQUARE_NODES, *(_node(i, f"Other{i}", "") for i in range(5, 2001))]
    for i in range(5, 2001):
        sources["host_forwarding"][i] = new_block()
    read = _square_read(R1_FLOATING)
    result = _simulate(sources, _link("r1-r2"), read, 1, 4)
    assert result["result"] == "survives"
    assert not read.wanted


def test_an_indirect_link_may_leave_the_far_port_up():
    sources = _square(back_through=3)
    sources["graph"]["edges"] = [{**SQUARE_EDGES[0], "protocol": "inferred-fdb"}, *SQUARE_EDGES[1:]]
    # A shared subnet, not evidence of a point-to-point link.
    sources["host_forwarding"][1] = _block(
        {f"{G}0": "192.0.2.1/24", f"{G}1": "203.0.113.17/29", f"{G}2": "203.0.113.5/30"},
        [_static(LAN_B, "203.0.113.18")],
    )
    sources["host_forwarding"][2] = _block(
        {f"{G}0": "203.0.113.18/29", f"{G}1": "203.0.113.9/30"}, [_static(LAN_B, "203.0.113.10")]
    )
    picks = [failure.Failure(failure.INTERFACE, node=2, interface="Gi0/0")]
    read = _square_read(R1_FLOATING.replace("203.0.113.2", "203.0.113.18"))
    result = _simulate(sources, picks, read, 1, 4)
    assert result["result"] == "unknown"
    assert {o["result"] for o in result["outcomes"]} == {"lost", "survives"}


def test_tracking_follows_both_outcomes_of_a_remote_failure():
    # R1 may keep sending to R2, which has lost the onward link. If
    # tracking withdraws that route, R1 switches to R3 instead.
    config = R1_FLOATING.replace("203.0.113.2\n", "203.0.113.2 track 10\n")
    result = _simulate(_square(back_through=3), _link("r2-r4"), _square_read(config), 1, 4)
    assert result["result"] == "unknown"
    assert {o["result"] for o in result["outcomes"]} == {"lost", "survives"}
    assert "tracked route" in result["summary"]
    # If neither way works, the uncertainty does not affect the answer.
    both = _link("r2-r4") + _link("r3-r4")
    result = _simulate(_square(back_through=3), both, _square_read(config), 1, 4)
    assert result["result"] == "lost"
    assert len(result["outcomes"]) == 2


def test_tracking_may_keep_a_denied_path_or_switch_to_a_working_one():
    sources = _square(back_through=3)
    sources["host_forwarding"][2]["policies"] = [policy_set("Transit", "firewall", "lan_in", [rule(1, "deny")])]
    sources["host_forwarding"][1]["interfaces"].append(
        interface(f"{G}3", "routed", ip="203.0.113.17", cidr="203.0.113.16/30")
    )
    config = R1_FLOATING.replace("203.0.113.2\n", "203.0.113.2 track 10\n")
    picks = [failure.Failure(failure.INTERFACE, node=1, interface="Gi0/3")]
    result = _simulate(sources, picks, _square_read(config), 1, 4)
    assert result["present"]["request"]["verdict"] == "blocked"
    assert {o["result"] for o in result["outcomes"]} == {"not_affected", "survives"}
    assert result["result"] == result["request"]["result"] == "unknown"
    assert "Transit" in result["summary"]


def test_a_route_that_stays_behind_a_switch_does_not_float():
    sources = _square(back_through=3)
    sources["graph"]["edges"] = SQUARE_EDGES[1:]
    result = _simulate(sources, [failure.Failure(failure.DEVICE, node=2)], _square_read(R1_FLOATING), 1, 4)
    assert result["result"] == "lost"
    assert any("distance 250 is configured but is not taken" in note for note in result["rules"])


def test_new_path_still_applies_firewall_rules():
    sources = _square(back_through=3)
    sources["host_forwarding"][3]["policies"] = [policy_set("Transit", "firewall", "lan_in", [rule(1, "deny")])]
    result = _simulate(sources, _link("r1-r2"), _square_read(R1_FLOATING), 1, 4)
    assert result["result"] == "blocked"
    assert "Transit" in result["summary"]


def test_withdrawal_falls_through_to_the_wider_route():
    sources = _square(back_through=3)
    sources["host_forwarding"][1]["routes"].append(_static("0.0.0.0/0", "203.0.113.6"))
    read = _square_read(R1_ONE_ROUTE + "ip route 0.0.0.0 0.0.0.0 203.0.113.6\n")
    result = _simulate(sources, _link("r1-r2"), read, 1, 4)
    assert result["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["R1", "R3", "R4"]


def test_no_route_capture_on_the_alternate_path_is_unknown():
    sources = _square(back_through=3)
    sources["route_captures"] = {1: WHEN, 2: WHEN, 4: WHEN}
    result = _simulate(sources, _link("r1-r2"), _square_read(R1_FLOATING), 1, 4)
    assert result["result"] == "unknown" and "No route table was collected for R3" in result["summary"]


def test_failed_local_address_does_not_answer():
    sources = _square(back_through=3)
    picks = [failure.Failure(failure.INTERFACE, node=4, interface="Gi0/2")]
    result = failure.simulate(
        sources, picks, _square_read(R1_ONE_ROUTE), SOURCE, "198.51.100.1", source_node=1, destination_node=4
    )
    assert result["result"] == "lost"


def test_a_failed_interface_takes_its_link_and_the_routes_out_of_it():
    picks = [failure.Failure(failure.INTERFACE, node=1, interface="Gi0/1")]
    result = _simulate(_square(back_through=3), picks, _square_read(R1_FLOATING), 1, 4)
    assert result["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["R1", "R3", "R4"]


def test_a_failed_device_is_seen_by_its_neighbor():
    picks = [failure.Failure(failure.DEVICE, node=2)]
    result = _simulate(_square(back_through=3), picks, _square_read(R1_FLOATING), 1, 4)
    assert result["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["R1", "R3", "R4"]
    assert result["failed"] == [{"kind": "device", "node": 2, "label": "R2"}]


def test_a_static_route_with_nothing_behind_it_is_lost():
    result = _simulate(_square(back_through=3), _link("r1-r2"), _square_read(R1_ONE_ROUTE), 1, 4)
    assert result["result"] == "lost" and result["request"]["result"] == "lost"
    assert f"No route to {DESTINATION}" in result["summary"]
    assert result["reply"] is None


def test_a_withdrawn_static_route_is_unknown_without_the_configuration():
    """A floating route can only be read from the configuration backup."""
    result = _simulate(_square(back_through=3), _link("r1-r2"), _square_read(None), 1, 4)
    assert result["result"] == "unknown" and result["label"] == "Unknown"
    assert "The configuration of R1 is not collected" in result["summary"]


def test_unexplained_missing_equal_static_is_not_promoted():
    result = _simulate(_square(back_through=3), _link("r1-r2"), _square_read(R1_BOTH), 1, 4)
    assert result["result"] == "unknown"
    assert "does not explain the static routes R1 uses now" in result["summary"]


def test_remote_failure_with_unknown_tracking_needs_the_backup():
    result = _simulate(_square(back_through=3), _link("r2-r4"), _square_read(None), 1, 4)
    assert result["result"] == "unknown"
    assert "Whether R1 tracks" in result["summary"]


def test_connected_delivery_to_a_failed_neighbor_subinterface_stops_before_reply():
    sources = _square(back_through=3)
    block = sources["host_forwarding"][2]
    block["interfaces"][0]["name"] = block["routes"][0]["interface"] = f"{G}0.10"
    picks = [failure.Failure(failure.INTERFACE, node=2, interface="Gi0/0.10")]
    result = failure.simulate(
        sources, picks, _square_read(R1_ONE_ROUTE), SOURCE, "203.0.113.2", source_node=1, destination_node=2
    )
    assert result["present"]["request"]["verdict"] == "allowed"
    assert result["result"] == "lost" and result["reply"] is None
    assert "holding 203.0.113.2 is down" in result["summary"]


def test_same_prefix_static_replaces_connected_before_default():
    sources = _square(back_through=3)
    sources["host_forwarding"][1]["routes"].append(_static("0.0.0.0/0", "203.0.113.2"))
    read = _square_read(R1_ONE_ROUTE + "ip route 203.0.113.0/30 203.0.113.6 200\n")
    tracer = failure.FailureTracer(sources, _link("r1-r2"), read)
    decision = tracer.decide(1, ipaddress.ip_network("203.0.113.2"))
    assert not decision.unknown
    assert any(r["prefix"] == "203.0.113.0/30" and r["next_hop"] == "203.0.113.6" for r in decision.routes)


def test_existing_ingress_denial_is_not_a_new_block():
    sources = _square(back_through=3)
    sources["host_forwarding"][1]["policies"] = [policy_set("Ingress", "firewall", "lan_in", [rule(1, "deny")])]
    result = _simulate(sources, _link("r3-r4"), _square_read(R1_ONE_ROUTE), 1, 4)
    assert result["present"]["request"]["verdict"] == "blocked"
    assert result["result"] == "not_affected" and result["simulated"] is None


def test_existing_missing_route_is_not_a_new_loss():
    sources = _square(back_through=3)
    sources["host_forwarding"][1]["routes"].pop()
    result = _simulate(sources, _link("r3-r4"), _square_read(None), 1, 4)
    assert result["present"]["request"]["verdict"] == "unreachable"
    assert result["result"] == "not_affected" and result["reply"] is None


def test_unwalked_ninth_route_prevents_a_definite_loss():
    sources = _square(back_through=3)
    # Each of the first eight gateways drops the flow. R3 is ninth.
    sources["graph"]["nodes"] = list(SQUARE_NODES)
    sources["graph"]["edges"] = list(SQUARE_EDGES)
    routes = []
    read = _square_read(None)
    for n in range(8):
        gid, peer = 10 + n, f"203.0.113.{33 + n}"
        sources["graph"]["nodes"].append(_node(gid, f"Drop{n}", peer))
        sources["graph"]["edges"].append(_edge(f"drop{n}", 1, f"{G}3", gid, f"{G}0"))
        sources["host_forwarding"][gid] = _block({f"{G}0": f"{peer}/28"}, [])
        routes.append(_static(LAN_B, peer))
    routes.append(_static(LAN_B, "203.0.113.6"))
    sources["host_forwarding"][1] = _block(
        {f"{G}0": "192.0.2.1/24", f"{G}1": "203.0.113.1/30", f"{G}2": "203.0.113.5/30", f"{G}3": "203.0.113.46/28"},
        routes,
    )
    read.configs[1] = failure.host_config("cisco_ios", "".join(f"ip route {LAN_B} {r['next_hop']}\n" for r in routes))
    result = _simulate(sources, _link("r1-r2"), read, 1, 4)
    assert result["result"] == result["request"]["result"] == "unknown"
    assert "incomplete" in result["summary"]


def test_a_flow_that_does_not_cross_the_failure_is_not_affected():
    result = _simulate(_square(back_through=2), _link("r3-r4"), _square_read(R1_FLOATING, back_through=2), 1, 4)
    assert result["result"] == "not_affected"
    assert result["request"]["result"] == result["reply"]["result"] == "not_affected"
    assert result["simulated"] is None and result["rules"] == []
    assert _labels(result["present"]["request"]) == ["R1", "R2", "R4"]


def test_a_return_path_that_breaks_makes_the_flow_lost():
    """The request finds the floating route. R4 does not see the failure and
    keeps sending the replies to R2, which has lost its route to R1."""
    result = _simulate(_square(back_through=2), _link("r1-r2"), _square_read(R1_FLOATING, back_through=2), 1, 4)
    assert result["request"]["result"] == "survives"
    assert result["reply"]["result"] == "lost"
    assert result["result"] == "lost"
    assert result["summary"].startswith("Lost. Replies: No path at R2")
    assert _labels(result["simulated"]["reply"]) == ["R4", "R2"]


def test_equal_cost_paths_lose_the_member_the_device_sees_go():
    result = _simulate(_square(back_through=3, both=True), _link("r1-r2"), _square_read(R1_BOTH), 1, 4)
    assert len(result["present"]["request"]["paths"]) == 1  # two paths now: the one shown and one more
    assert result["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["R1", "R3", "R4"]
    assert "paths" not in result["simulated"]["request"]
    assert f"R1: 1 of 2 equal-cost paths to {LAN_B} remains." in result["rules"]


def test_an_equal_cost_member_that_leads_nowhere_survives_in_part():
    """R1 does not see the link between R2 and R4 go: it keeps sharing the
    traffic with R2, which has no route left."""
    result = _simulate(_square(back_through=3, both=True), _link("r2-r4"), _square_read(R1_BOTH), 1, 4)
    assert result["request"]["result"] == "survives_in_part"
    assert result["result"] == "survives_in_part" and result["label"] == "Survives in part"
    assert _labels(result["simulated"]["request"]) == ["R1", "R3", "R4"]
    (other,) = result["simulated"]["request"]["paths"]
    assert other["verdict"] == "unreachable" and _labels(other) == ["R1", "R2"]


# ── OSPF ─────────────────────────────────────────────────────────────────────
#
#         LAN A - Dist1 -10- Core1 -10- Edge - LAN B
#                     \--10- Core2 -20--/

OSPF_NODES = [
    _node(11, "Dist1", "192.0.2.1"),
    _node(12, "Core1", "203.0.113.2"),
    _node(13, "Core2", "203.0.113.6"),
    _node(14, "Edge", "198.51.100.1"),
]
OSPF_EDGES = [
    _edge("d1-c1", 11, f"{G}1", 12, f"{G}0"),
    _edge("d1-c2", 11, f"{G}2", 13, f"{G}0"),
    _edge("c1-e", 12, f"{G}1", 14, f"{G}0"),
    _edge("c2-e", 13, f"{G}1", 14, f"{G}1"),
]
RID = {host: f"203.0.113.{host + 100}" for host in range(11, 15)}


def _ospf_sources() -> dict:
    blocks = {
        11: _block(
            {f"{G}0": "192.0.2.1/24", f"{G}1": "203.0.113.1/30", f"{G}2": "203.0.113.5/30"},
            [_learned(LAN_B, "203.0.113.2", "OSPF", 110, 21, f"{G}1")],
        ),
        12: _block(
            {f"{G}0": "203.0.113.2/30", f"{G}1": "203.0.113.9/30"},
            [
                _learned(LAN_B, "203.0.113.10", "OSPF", 110, 11, f"{G}1"),
                _learned(LAN_A, "203.0.113.1", "OSPF", 110, 11, f"{G}0"),
            ],
        ),
        13: _block(
            {f"{G}0": "203.0.113.6/30", f"{G}1": "203.0.113.13/30"},
            [
                _learned(LAN_B, "203.0.113.14", "OSPF", 110, 21, f"{G}1"),
                _learned(LAN_A, "203.0.113.5", "OSPF", 110, 11, f"{G}0"),
            ],
        ),
        14: _block(
            {f"{G}0": "203.0.113.10/30", f"{G}1": "203.0.113.14/30", f"{G}2": "198.51.100.1/24"},
            [_learned(LAN_A, "203.0.113.9", "OSPF", 110, 21, f"{G}0")],
        ),
    }
    return _sources(OSPF_NODES, blocks, OSPF_EDGES)


def _router(rid: str, *links: dict) -> dict:
    return {"id": rid, "adv_router": rid, "abr": False, "asbr": False, "links": list(links)}


def _p2p(neighbor: int, address: str, cost: int) -> list[dict]:
    """A point-to-point link of a router entry and the stub of its /30."""
    network = str(ipaddress.ip_interface(f"{address}/30").network.network_address)
    return [
        {"type": "point-to-point", "id": RID[neighbor], "data": address, "metric": cost},
        {"type": "stub", "id": network, "data": "255.255.255.252", "metric": cost},
    ]


def _lan(network: str) -> dict:
    return {"type": "stub", "id": network, "data": "255.255.255.0", "metric": 1}


def _ospf_state(host: int, *, dist1_to_core1: int = 10) -> dict:
    """The area 0 database as ``host`` holds it."""
    routers = [
        _router(RID[11], *_p2p(12, "203.0.113.1", dist1_to_core1), *_p2p(13, "203.0.113.5", 10), _lan("192.0.2.0")),
        _router(RID[12], *_p2p(11, "203.0.113.2", 10), *_p2p(14, "203.0.113.9", 10)),
        _router(RID[13], *_p2p(11, "203.0.113.6", 10), *_p2p(14, "203.0.113.13", 20)),
        _router(RID[14], *_p2p(12, "203.0.113.10", 10), *_p2p(13, "203.0.113.14", 20), _lan("198.51.100.0")),
    ]
    process = {"process": "1", "router_id": RID[host], "areas": {"0.0.0.0": {"routers": routers}}, "externals": []}
    return {"running": True, "processes": [process], "interfaces": [], "neighbors": []}


def test_ospf_takes_the_next_shortest_path_from_the_database():
    read = _collected([11, 12, 13, 14], routing={host: {"ospf": _ospf_state(host)} for host in RID})
    result = _simulate(_ospf_sources(), _link("d1-c1"), read, 11, 14)
    assert _labels(result["present"]["request"]) == ["Dist1", "Core1", "Edge"]
    assert result["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["Dist1", "Core2", "Edge"]
    # The replies are worked out at Edge, which does not see the link go.
    assert result["reply"]["result"] == "survives"
    assert _labels(result["simulated"]["reply"]) == ["Edge", "Core2", "Dist1"]
    assert (
        f"Dist1: OSPF route to {LAN_B} via Core2 (cost 31), recomputed from the area 0.0.0.0 database read from "
        f"Dist1 on {WHEN}."
    ) in result["rules"]


def _redistributed():
    sources = _ospf_sources()
    state = _ospf_state(11)["processes"][0]
    for router in state["areas"]["0.0.0.0"]["routers"]:
        router["links"] = [link for link in router["links"] if link["id"] != "198.51.100.0"]
    state["externals"] = [
        {"prefix": LAN_B, "adv_router": RID[12], "metric_type": 1, "metric": 50},
        {"prefix": LAN_B, "adv_router": RID[13], "metric_type": 2, "metric": 5},
    ]
    sources["host_forwarding"][11]["routes"][-1]["source"] = "OSPF external type 1"
    routing = {host: {"ospf": _ospf_state(host)} for host in RID}
    routing[11]["ospf"]["processes"] = [state]
    configs = {}
    for host, next_hop in ((12, "203.0.113.10"), (13, "203.0.113.14")):
        sources["host_forwarding"][host]["routes"][-2] = _static(LAN_B, next_hop)
        configs[host] = f"router ospf 1\n redistribute static subnets\nip route {LAN_B} {next_hop}\n"
    return sources, _collected(list(RID), configs, routing)


def test_ospf_external_routes_prefer_type_one_then_fail_over_to_type_two():
    sources, read = _redistributed()
    result = _simulate(sources, [failure.Failure(failure.DEVICE, node=12)], read, 11, 14)
    assert result["result"] == "survives"
    assert any("via Core2 (cost 5)" in note for note in result["rules"])


def test_ospf_advertiser_stays_up_but_redistributed_static_is_lost():
    sources, read = _redistributed()
    result = _simulate(sources, _link("c1-e"), read, 11, 14)
    assert result["result"] == "unknown"
    assert "source of the OSPF advertisement" in result["summary"]


def test_ospf_summary_cannot_hide_a_failed_source():
    sources, read = _redistributed()
    process = read.routing[11]["ospf"]["data"]["processes"][0]
    process["externals"] = []
    process["areas"]["0.0.0.0"]["summaries"] = [{"prefix": LAN_B, "adv_router": RID[12], "metric": 10}]
    sources["host_forwarding"][11]["routes"][-1]["source"] = "OSPF inter area"
    result = _simulate(sources, _link("c1-e"), read, 11, 14)
    assert result["result"] == "unknown" and "source of the OSPF advertisement" in result["summary"]


def test_ospf_sham_link_is_unknown_even_without_a_summary():
    read = _collected(
        list(RID),
        {11: "router ospf 1\n area 1 sham-link 192.0.2.1 192.0.2.2\n"},
        {host: {"ospf": _ospf_state(host)} for host in RID},
    )
    result = _simulate(_ospf_sources(), _link("d1-c1"), read, 11, 14)
    assert result["result"] == "unknown" and "sham link" in result["summary"]


@pytest.mark.parametrize(("distance", "winner"), [(250, "OSPF route"), (90, "static route")])
def test_ospf_and_floating_static_compete_for_withdrawn_prefix(distance, winner):
    sources = _ospf_sources()
    sources["host_forwarding"][11]["routes"][-1] = _static(LAN_B, "203.0.113.2")
    config = R1_FLOATING.replace("250", str(distance)) + "router ospf 1\n"
    read = _collected(list(RID), {11: config}, {host: {"ospf": _ospf_state(host)} for host in RID})
    result = _simulate(sources, _link("d1-c1"), read, 11, 14)
    assert result["result"] == "survives"
    assert any(note.startswith(f"Dist1: {winner}") for note in result["rules"])


def test_ospf_would_already_have_beaten_the_captured_static_route():
    sources = _ospf_sources()
    sources["host_forwarding"][11]["routes"][-1] = {**_static(LAN_B, "203.0.113.6"), "distance": 150}
    config = f"ip route {LAN_B} 203.0.113.6 150\nrouter ospf 1\n"
    read = _collected(list(RID), {11: config}, {host: {"ospf": _ospf_state(host)} for host in RID})
    result = _simulate(sources, _link("d1-c2"), read, 11, 14)
    assert _labels(result["present"]["request"]) == ["Dist1", "Core2", "Edge"]
    assert result["result"] == "unknown"
    assert "OSPF data does not explain the route Dist1 uses now" in result["summary"]


def test_ospf_truncated_state_is_not_used():
    read = _collected(list(RID), routing={host: {"ospf": _ospf_state(host)} for host in RID})
    read.routing[11]["ospf"]["truncated"] = True
    result = _simulate(_ospf_sources(), _link("d1-c1"), read, 11, 14)
    assert result["result"] == "unknown" and "storage limit" in result["summary"]


def test_an_ospf_route_is_unknown_without_the_database():
    read = _collected([11, 12, 13, 14], routing={host: {"ospf": _ospf_state(host)} for host in (12, 13, 14)})
    result = _simulate(_ospf_sources(), _link("d1-c1"), read, 11, 14)
    assert result["result"] == "unknown"
    assert f"Dist1 learned its route to {LAN_B} by OSPF and loses it with GigabitEthernet0/1" in result["summary"]
    assert "The OSPF data of Dist1 is not collected" in result["summary"]
    assert _labels(result["simulated"]["request"]) == ["Dist1"]


def test_an_ospf_database_that_does_not_explain_the_present_route_is_unknown():
    """The database says Core2 is the shorter way; the route table says Core1."""
    routing = {host: {"ospf": _ospf_state(host, dist1_to_core1=50)} for host in RID}
    result = _simulate(_ospf_sources(), _link("d1-c1"), _collected([11, 12, 13, 14], routing=routing), 11, 14)
    assert result["result"] == "unknown"
    assert "The collected OSPF data does not explain the route Dist1 uses now." in result["summary"]


# ── BGP ──────────────────────────────────────────────────────────────────────
#
#         LAN A - Edge1 ----- Remote - LAN B            Edge1, Edge2: AS 65000
#                   |           |                       Remote: AS 64500
#                 Edge2 --------/

BGP_NODES = [_node(21, "Edge1", "192.0.2.1"), _node(22, "Edge2", "203.0.113.10"), _node(23, "Remote", "198.51.100.1")]
BGP_EDGES = [
    _edge("e1-remote", 21, f"{G}1", 23, f"{G}0"),
    _edge("e2-remote", 22, f"{G}1", 23, f"{G}1"),
    _edge("e1-e2", 21, f"{G}2", 22, f"{G}2"),
]


def _bgp_sources() -> dict:
    blocks = {
        21: _block(
            {f"{G}0": "192.0.2.1/24", f"{G}1": "203.0.113.1/30", f"{G}2": "203.0.113.9/30"},
            [_learned(LAN_B, "203.0.113.2", "BGP", 20, 0)],
        ),
        22: _block(
            {f"{G}1": "203.0.113.5/30", f"{G}2": "203.0.113.10/30"},
            [_learned(LAN_B, "203.0.113.9", "BGP", 200, 0), _static(LAN_A, "203.0.113.9")],
        ),
        23: _block(
            {f"{G}0": "203.0.113.2/30", f"{G}1": "203.0.113.6/30", f"{G}2": "198.51.100.1/24"},
            [_static(LAN_A, "203.0.113.5")],
        ),
    }
    return _sources(BGP_NODES, blocks, BGP_EDGES)


def _session(peer: str, remote_as: str, external: bool) -> dict:
    return {
        "peer": peer,
        "remote_as": remote_as,
        "state": "Established",
        "established": True,
        "external": external,
        "update_source": "",
        "local_address": "",
    }


def _path(hop: str, *, best: bool, internal: bool = False, local_pref: int | None = None, weight: int = 0) -> dict:
    return {
        "prefix": LAN_B,
        "next_hop": hop,
        "metric": 0,
        "local_pref": local_pref,
        "weight": weight,
        "as_path": "" if hop == "0.0.0.0" else "64500",  # noqa: S104 - a next hop
        "origin": "i",
        "status": "*>" if best else "*",
        "valid": True,
        "best": best,
        "internal": internal,
    }


def _bgp_state(local_as: str, sessions: list[dict], paths: list[dict]) -> dict:
    table = {"read": True, "reason": "", "paths": paths, "prefixes_seen": 1}
    return {"running": True, "router_id": "203.0.113.101", "local_as": local_as, "sessions": sessions, "table": table}


# Edge1 prefers what Remote sends it (local preference 200), and Edge2 uses
# Edge1's path over its own from Remote.
BGP_ROUTING = {
    21: {
        "bgp": _bgp_state(
            "65000",
            [_session("203.0.113.2", "64500", True), _session("203.0.113.10", "65000", False)],
            [_path("203.0.113.2", best=True, local_pref=200)],
        )
    },
    22: {
        "bgp": _bgp_state(
            "65000",
            [_session("203.0.113.6", "64500", True), _session("203.0.113.9", "65000", False)],
            [_path("203.0.113.9", best=True, internal=True, local_pref=200), _path("203.0.113.6", best=False)],
        )
    },
    23: {
        "bgp": _bgp_state(
            "64500",
            [_session("203.0.113.1", "65000", True), _session("203.0.113.5", "65000", True)],
            [_path("0.0.0.0", best=True, weight=32768)],  # noqa: S104 - a next hop
        )
    },
}
EDGE1 = """\
hostname edge1
router bgp 65000
 neighbor 203.0.113.2 remote-as 64500
 neighbor 203.0.113.2 route-map PREFER in
 neighbor 203.0.113.10 remote-as 65000
 neighbor 203.0.113.10 next-hop-self
"""
EDGE2 = """\
hostname edge2
router bgp 65000
 neighbor 203.0.113.6 remote-as 64500
 neighbor 203.0.113.9 remote-as 65000
 neighbor 203.0.113.9 next-hop-self
ip route 192.0.2.0 255.255.255.0 203.0.113.9
"""
REMOTE = """\
hostname remote
router bgp 64500
 neighbor 203.0.113.1 remote-as 65000
 neighbor 203.0.113.5 remote-as 65000
ip route 192.0.2.0 255.255.255.0 203.0.113.5
"""


def test_bgp_chooses_again_and_the_other_router_sends_its_path():
    """Edge1 loses its only path. Edge2 falls back to its own path from
    Remote and, as a path from outside, sends it to Edge1."""
    read = _collected([21, 22, 23], {21: EDGE1, 22: EDGE2, 23: REMOTE}, BGP_ROUTING)
    result = _simulate(_bgp_sources(), _link("e1-remote"), read, 21, 23)
    assert _labels(result["present"]["request"]) == ["Edge1", "Remote"]
    assert result["result"] == "survives" and result["request"]["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["Edge1", "Edge2", "Remote"]
    assert result["reply"]["result"] == "not_affected"
    assert any(
        rule.startswith(f"Edge1: BGP route {LAN_B} via Edge2, which now prefers its path from 203.0.113.6")
        for rule in result["rules"]
    )
    assert any(rule.startswith(f"Edge2: BGP route {LAN_B} via 203.0.113.6") for rule in result["rules"])


def _bgp_with_static(distance: int):
    sources = _bgp_sources()
    edge = sources["host_forwarding"][21]
    edge["routes"][-1] = {**_static(LAN_B, "203.0.113.18"), "distance": distance}
    extra = _block({f"{G}3": "203.0.113.17/30"}, [])
    edge["routes"].extend(extra["routes"])
    edge["interfaces"].extend(extra["interfaces"])
    config = EDGE1 + f"ip route {LAN_B} 203.0.113.18 {distance}\nip route {LAN_B} 203.0.113.10 250\n"
    read = _collected([21, 22, 23], {21: config, 22: EDGE2, 23: REMOTE}, BGP_ROUTING)
    return sources, read, [failure.Failure(failure.INTERFACE, node=21, interface="Gi0/3")]


def test_collected_bgp_route_outranks_floating_static():
    sources, read, picks = _bgp_with_static(1)
    result = _simulate(sources, picks, read, 21, 23)
    assert result["result"] == "survives"
    assert _labels(result["simulated"]["request"]) == ["Edge1", "Remote"]


def test_external_bgp_would_already_have_beaten_the_captured_static_route():
    # The external path (20) wins before the failure, even though the new
    # internal path (200) would have lost to the captured static (150).
    sources, read, picks = _bgp_with_static(150)
    result = _simulate(sources, picks + _link("e1-remote"), read, 21, 23)
    assert result["result"] == "unknown"
    assert "BGP data does not explain the route Edge1 uses now" in result["summary"]


def test_retained_external_next_hop_is_not_the_internal_sender():
    routing = deepcopy(BGP_ROUTING)
    routing[21]["bgp"]["table"]["paths"] = [_path("203.0.113.2", best=True, internal=True)]
    read = _collected([21, 22, 23], {21: EDGE1, 22: EDGE2, 23: REMOTE}, routing)
    picks = [failure.Failure(failure.DEVICE, node=22)]
    result = _simulate(_bgp_sources(), picks, read, 21, 23)
    assert result["request"]["result"] == "lost"
    assert any("no BGP path" in note for note in result["rules"])
    routing[21]["bgp"]["sessions"].append(_session("203.0.113.100", "65000", False))
    result = _simulate(_bgp_sources(), picks, read, 21, 23)
    assert result["result"] == "unknown" and "Which BGP neighbor" in result["summary"]


def test_parallel_sessions_match_both_endpoint_addresses():
    tracer = failure.FailureTracer(_bgp_sources(), _link("e1-remote"), failure.Collected())
    speaker = {"gid": 21, "label": "Edge1"}
    session = {**_session("203.0.113.10", "65000", False), "local_address": "203.0.113.9"}
    receiver = {
        "sessions": [
            {**_session("192.0.2.1", "65000", False), "local_address": "203.0.113.5"},
            {**_session("203.0.113.9", "65000", False), "local_address": "203.0.113.10"},
        ]
    }
    assert tracer._reverse_session(speaker, session, receiver) == "203.0.113.9"
    session["local_address"] = "192.0.2.1"
    with pytest.raises(failure._NotDecided, match="reverse BGP session"):
        tracer._reverse_session(speaker, session, receiver)


def _routed_bgp(*, new_best: bool):
    """R1 reaches R4's session address through R2 and R3, R4 returns by R3."""
    sources = _square(back_through=3)
    hop = "198.51.100.1"
    primary = "203.0.113.18"
    routes = [_static(f"{hop}/32", via) for via in ("203.0.113.2", "203.0.113.6")]
    routes.append(_learned(LAN_B, primary if new_best else hop, "BGP", 20, 0))
    sources["host_forwarding"][1] = _block(
        {f"{G}0": "192.0.2.1/24", f"{G}1": "203.0.113.1/30", f"{G}2": "203.0.113.5/30", f"{G}3": "203.0.113.17/30"},
        routes,
    )
    configs = {
        **SQUARE_CONFIGS,
        1: f"router bgp 65000\nip route {hop}/32 203.0.113.2\nip route {hop}/32 203.0.113.6\n",
        4: SQUARE_CONFIGS[4] + "router bgp 64500\n",
    }
    paths = [_path(hop, best=not new_best)]
    if new_best:
        paths.append(_path(primary, best=True, local_pref=200))
    routing = {
        1: {"bgp": _bgp_state("65000", [_session(hop, "64500", True), _session(primary, "64501", True)], paths)},
        4: {
            "bgp": _bgp_state(
                "64500", [_session("192.0.2.1", "65000", True)], [_path("0.0.0.0", best=True, weight=32768)]
            )
        },  # noqa: S104 - a next hop
    }
    return sources, _collected([1, 2, 3, 4], configs, routing)


def test_routed_bgp_session_drops_when_only_the_reverse_route_is_lost():
    sources, read = _routed_bgp(new_best=False)
    # The link failure leaves R1's path via R2, but R4 only knows R3,
    # which loses its route to R1.
    result = _simulate(sources, _link("r1-r3"), read, 1, 4)
    assert result["request"]["result"] == "lost"
    assert any("no BGP path" in note for note in result["rules"])


@pytest.mark.parametrize("mixed", [False, True])
def test_routed_bgp_reverse_next_hop_loses_its_address_but_not_the_link(mixed):
    sources, read = _routed_bgp(new_best=False)
    blocks = sources["host_forwarding"]
    # Data in both directions and the forward session path can still use R2.
    blocks[1]["routes"] = [r for r in blocks[1]["routes"] if r.get("next_hop") != "203.0.113.6"]
    read.configs[1] = failure.host_config("cisco_ios", "router bgp 65000\nip route 198.51.100.1/32 203.0.113.2\n")
    blocks[3]["interfaces"][1]["name"] = blocks[3]["routes"][1]["interface"] = f"{G}1.10"
    blocks[4]["routes"][-1] = _static(LAN_A, "203.0.113.9")
    config = f"router bgp 64500\nip route {LAN_A} 203.0.113.9\n"
    for via in (["203.0.113.13", "203.0.113.9"] if mixed else ["203.0.113.13"]):
        blocks[4]["routes"].append(_static("192.0.2.1/32", via))
        config += f"ip route 192.0.2.1/32 {via}\n"
    read.configs[4] = failure.host_config("cisco_ios", config)
    picks = [failure.Failure(failure.INTERFACE, node=3, interface="Gi0/1.10")]
    result = _simulate(sources, picks, read, 1, 4)
    if mixed:
        assert result["result"] == "unknown"
        assert "BGP session of R4" in result["summary"]
    else:
        assert result["result"] == result["request"]["result"] == "lost"
        assert _labels(result["simulated"]["request"]) == ["R1"]
        assert any(f"R1: no BGP path to {LAN_B}" in note for note in result["rules"])


@pytest.mark.parametrize("new_best", [False, True])
def test_recursive_bgp_walks_both_underlay_paths_and_checks_their_rules(new_best):
    sources, read = _routed_bgp(new_best=new_best)
    sources["host_forwarding"][3]["policies"] = [
        policy_set("Transit", "firewall", "lan_in", [rule(1, "deny", dst=[LAN_B])])
    ]
    picks = [failure.Failure(failure.INTERFACE, node=1, interface="Gi0/3")]
    result = _simulate(sources, picks, read, 1, 4)
    request = result["simulated"]["request"]
    assert result["request"]["result"] == "survives_in_part"
    assert _labels(request) == ["R1", "R2", "R4"]
    assert request["paths"][0]["verdict"] == "blocked"
    assert "Transit" in request["paths"][0]["summary"]


def test_inbound_internet_handoff_requires_advertisement_to_surviving_provider():
    sources = _bgp_sources()
    sources["host_forwarding"].pop(23)
    state = _bgp_state("65000", [_session("203.0.113.2", "64500", True), _session("203.0.113.14", "64501", True)], [])
    state["advertised"] = {"203.0.113.2": {"read": True, "prefixes": [LAN_A]}}
    block = sources["host_forwarding"][21]
    extra = _block({f"{G}3": "203.0.113.13/30"}, [])
    block["interfaces"].extend(extra["interfaces"])
    block["routes"].extend(extra["routes"])
    read = _collected([21], {21: EDGE1}, {21: {"bgp": state}})
    tracer = failure.FailureTracer(sources, [failure.Failure(failure.INTERFACE, node=21, interface="Gi0/1")], read)
    flow = Flow(ipaddress.ip_network(DESTINATION), ipaddress.ip_network(SOURCE), "", None, None)
    walk = _Walk(True, 21, flow, {}, set())
    assert tracer._internet(_Arrival(node=None, first=True), walk) is None
    assert "advertised to the surviving provider" in tracer._direction(walk)["summary"]
    state["advertised"]["203.0.113.14"] = {"read": True, "prefixes": [LAN_A]}
    following = tracer._internet(_Arrival(node=None, first=True), _Walk(True, 21, flow, {}, set()))
    assert following and following.node == 21


@pytest.mark.parametrize("picks", [[failure.Failure(failure.DEVICE, node=2)], _link("r1-r2")])
def test_cloud_segments_cannot_bypass_a_failed_gateway_or_attachment(picks):
    tracer = failure.FailureTracer(_square(back_through=3), picks, failure.Collected())
    tracer.graph_of.update({(-1, "transit"): 2, (-1, "exit"): 4})
    adapter = SimpleNamespace(
        org_ref=-1,
        network_id=lambda _: "",
        cross=lambda *_args, **_kwargs: {"segments": [("transit", []), ("exit", [])], "kind": "delivered"},
    )
    flow = Flow(ipaddress.ip_network(SOURCE), ipaddress.ip_network(DESTINATION), "", None, None)
    walk = _Walk(False, 4, flow, {}, set())
    tracer._cloud(_Arrival(node=1, first=True), walk, adapter, "entry")
    direction = tracer._direction(walk)
    assert not walk.delivered and direction["verdict"] == "unknown"
    assert "Cloud failover" in direction["summary"]
    assert _labels(direction) == ["R1", "R2"]


def test_bgp_is_unknown_when_a_policy_decides_what_is_sent():
    edge2 = EDGE2.replace(" neighbor 203.0.113.9 next-hop-self\n", " neighbor 203.0.113.9 route-map TO-EDGE out\n")
    read = _collected([21, 22, 23], {21: EDGE1, 22: edge2, 23: REMOTE}, BGP_ROUTING)
    result = _simulate(_bgp_sources(), _link("e1-remote"), read, 21, 23)
    assert result["result"] == "unknown"
    assert (
        "Whether Edge2 sends its new path to Edge1 depends on route-map TO-EDGE, which is not read."
        in result["summary"]
    )


def test_bgp_is_unknown_without_the_bgp_table():
    routing = {host: state for host, state in BGP_ROUTING.items() if host != 21}
    read = _collected([21, 22, 23], {21: EDGE1, 22: EDGE2, 23: REMOTE}, routing)
    result = _simulate(_bgp_sources(), _link("e1-remote"), read, 21, 23)
    assert result["result"] == "unknown"
    assert "The BGP data of Edge1 is not collected" in result["summary"]


def test_bgp_must_reproduce_the_present_best_path():
    routing = deepcopy(BGP_ROUTING)
    routing[22]["bgp"]["table"]["paths"][1]["weight"] = 500
    read = _collected([21, 22, 23], {21: EDGE1, 22: EDGE2, 23: REMOTE}, routing)
    result = _simulate(_bgp_sources(), _link("e1-remote"), read, 21, 23)
    assert result["result"] == "unknown"
    assert "does not explain the route Edge2 uses now" in result["summary"]


# ── Picks, what is asked for, the configuration ──────────────────────────────


def test_a_host_that_was_not_read_is_asked_for():
    """The caller loads the hosts named in ``wanted`` and asks again."""
    collected = failure.Collected()
    result = _simulate(_square(back_through=3), _link("r1-r2"), collected, 1, 4)
    assert result["result"] == "unknown"
    assert 1 in collected.wanted


def test_a_pick_that_is_not_on_the_map_is_refused():
    sources, read = _square(back_through=3), _square_read(R1_FLOATING)
    for picks in (
        [],
        _link("no-such-link"),
        [failure.Failure(failure.DEVICE, node=99)],
        [failure.Failure(failure.INTERFACE, node=1, interface="Serial9/9")],
        [failure.Failure(failure.DEVICE, node=n) for n in (1, 2, 3, 4)] + _link("r1-r2"),
    ):
        with pytest.raises(failure.PickError):
            _simulate(sources, picks, read, 1, 4)


def test_picks_of_a_request():
    picks = parse_picks(["12"], ["r1-r2"], ["3|GigabitEthernet0/1"])
    assert picks == [
        failure.Failure(failure.DEVICE, node=12),
        failure.Failure(failure.LINK_PICK, edge="r1-r2"),
        failure.Failure(failure.INTERFACE, node=3, interface="GigabitEthernet0/1"),
    ]
    for devices, links, interfaces in (
        ([], [], []),
        ([], [], ["GigabitEthernet0/1"]),
        (["1", "2", "3"], ["a", "b"], []),
    ):
        with pytest.raises(failure.PickError):
            parse_picks(devices, links, interfaces)


def test_a_tracked_static_route_is_read_from_the_configuration():
    config = parse_config("ip route 0.0.0.0 0.0.0.0 198.51.100.1 track 1\nip route 0.0.0.0 0.0.0.0 203.0.113.1 250\n")
    assert config.tracking_read
    assert [(route.next_hop, route.distance, route.tracked) for route in config.static_routes] == [
        ("198.51.100.1", None, True),
        ("203.0.113.1", 250, False),
    ]
    bfd = parse_config(
        "ip route static bfd Gi0/1 198.51.100.1\nip route 192.0.2.0/24 GigabitEthernet0/1 198.51.100.1\n"
    )
    assert len(bfd.static_routes) == 1 and bfd.static_routes[0].tracked


def test_bgp_settings_of_a_configuration():
    settings = failure.bgp_settings(
        "router bgp 65000\n"
        " bgp default local-preference 150\n"
        " neighbor CORE peer-group\n"
        " neighbor CORE route-map TO-CORE out\n"
        " neighbor 203.0.113.2 peer-group CORE\n"
        " neighbor 203.0.113.3 remote-as 65000\n"
        " neighbor 203.0.113.3 next-hop-self\n"
        " maximum-paths 2\n"
        " address-family ipv4 vrf GUEST\n"
        "  neighbor 203.0.113.9 route-map GUEST-IN in\n"
        " exit-address-family\n"
        "router ospf 1\n"
        " neighbor 203.0.113.7 route-map NOT-BGP in\n"
    )
    assert settings["local_pref"] == 150
    assert settings["policies"] == {"CORE": {"out": "route-map TO-CORE"}}
    assert settings["groups"] == {"203.0.113.2": "CORE"}
    assert settings["next_hop_self"] == ["203.0.113.3"]
    assert settings["unsupported"] == ["BGP multipath"]


# ── The API ──────────────────────────────────────────────────────────────────

API = f"/api/topology/path/failure?source={SOURCE}&destination={DESTINATION}"


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def test_api_refuses_a_request_with_no_pick_or_too_many(admin):
    none = admin.get(API)
    assert none.status_code == 400, none.text
    assert none.json()["error"]["message"] == "Pick at least one device, link or interface to fail."
    many = admin.get(API + "".join(f"&link=l{n}" for n in range(3)) + "&device=1&device=2")
    assert many.status_code == 400, many.text
    assert admin.get(f"{API}&interface=GigabitEthernet0/1").status_code == 400
    unknown = admin.get(f"{API}&device=424242")
    assert unknown.status_code == 400, unknown.text
    assert unknown.json()["error"]["message"] == "A device picked to fail is not on the map."


def test_api_is_refused_to_a_user_limited_to_some_groups(admin):
    """The simulation reads the whole map: a limited user gets no answer,
    whatever is picked."""
    created = admin.post("/api/inventory", json={"name": "fs-site"})
    assert created.status_code == 201, created.text
    limited = user_client(admin, "fs-limited", features=["topology"], read_groups=[int(created.json()["id"])])
    assert limited.get(f"{API}&device=1").status_code == 403
    assert user_client(admin, "fs-outsider", features=["inventory"]).get(f"{API}&device=1").status_code == 403
