"""Tests for the failure simulation of a path trace
(``netcontrol.integrations.pathtrace.failure``): a flow traced as if a
device, a link or an interface were down, with static, equal-cost, OSPF and
BGP routes worked out again, the takeovers inside a site (a port channel
that loses a member, spanning tree, HSRP and VRRP, a stack, a firewall pair),
a return path that breaks, and the cases the collected data does not decide:
a standby that is unhealthy now, and data that is missing; and for what a
failure affects (``netcontrol.failure_impact``,
``GET /api/topology/failure/impact``): saved paths, services, sites and
devices, for a failed device, link, site and circuit and for a user limited
to some inventory groups. Every network here is invented.
"""

from __future__ import annotations

import asyncio
import ipaddress
from copy import deepcopy
from types import SimpleNamespace

import pytest
import routes.database as db
from netcontrol import failure_impact
from netcontrol.integrations.meraki.forwarding import interface, new_block, policy_set, rule
from netcontrol.integrations.pathtrace import failure, takeover
from netcontrol.integrations.pathtrace.engine import Flow, Tracer, _Arrival, _Walk
from netcontrol.integrations.pathtrace.ios_config import parse_config
from netcontrol.integrations.pathtrace.route_tables import route_entry
from netcontrol.routes import meraki_topology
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
    # A stack member: the device and the member's number.
    assert parse_picks([], [], [], ["3|2"]) == [failure.Failure(failure.MEMBER, node=3, member="2")]
    for members in (["3"], ["3|two"], ["|2"]):
        with pytest.raises(failure.PickError):
            parse_picks([], [], [], members)
    with pytest.raises(failure.PickError):
        parse_picks(["1", "2"], ["a"], ["3|GigabitEthernet0/1"], ["3|2"])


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


# ── Takeovers inside a site ──────────────────────────────────────────────────
#
#   192.0.2.50 - Access 01 --- Dist 01 --- Core 01 - LAN B
#                    \            |          /
#                     \------- Dist 02 -----/
#
# Dist 01 and Dist 02 hold the gateway 192.0.2.1 of VLAN 20. Access 01's
# trunk to Dist 02 is the one spanning tree blocks now.

GE = "GigabitEthernet1/0/"
VIP = "192.0.2.1"
SITE_NODES = [
    _node(1, "Access 01", "192.0.2.10"),
    _node(2, "Dist 01", "192.0.2.2"),
    _node(3, "Dist 02", "192.0.2.3"),
    _node(4, "Core 01", "198.51.100.1"),
]


def _ports(block: dict, *names: str) -> dict:
    """Switch ports with no address of their own, up."""
    block["interfaces"].extend(interface(name, "switch") for name in names)
    return block


def _dist(address: str, uplink: str, core: str, protocol: str) -> dict:
    block = _block({"Vlan20": f"{address}/24", f"{GE}24": f"{uplink}/30"}, [_static(LAN_B, core)])
    _ports(block, f"{GE}1", f"{GE}2")
    block["interfaces"].append(interface(f"Vlan20 ({protocol} {VIP})", "routed", ip=VIP, cidr=LAN_A, of="Vlan20"))
    return block


def _site(*, protocol: str = "HSRP", access_to_dist2: bool = True, dist_link: bool = True) -> dict:
    blocks = {
        1: _ports(_block({}, []), f"{GE}47", f"{GE}48"),
        2: _dist("192.0.2.2", "203.0.113.1", "203.0.113.2", protocol),
        3: _dist("192.0.2.3", "203.0.113.5", "203.0.113.6", protocol),
        4: _block(
            {f"{G}0": "203.0.113.2/30", f"{G}1": "203.0.113.6/30", f"{G}2": "198.51.100.1/24"},
            [_static(LAN_A, "203.0.113.1")],
        ),
    }
    edges = [
        _edge("a1-d1", 1, f"{GE}47", 2, f"{GE}1"),
        _edge("d1-c", 2, f"{GE}24", 4, f"{G}0"),
        _edge("d2-c", 3, f"{GE}24", 4, f"{G}1"),
    ]
    if access_to_dist2:
        edges.append(_edge("a1-d2", 1, f"{GE}48", 3, f"{GE}1"))
    if dist_link:
        edges.append(_edge("d1-d2", 2, f"{GE}2", 3, f"{GE}2"))
    return _sources(SITE_NODES, blocks, edges)


def _trunk(name: str, allowed: str = "") -> str:
    return f"interface {name}\n switchport mode trunk\n" + (
        f" switchport trunk allowed vlan {allowed}\n" if allowed else ""
    )


def _dist_config(core: str) -> str:
    return (
        f"hostname dist\n{_trunk(f'{GE}1')}{_trunk(f'{GE}2')}"
        f"interface {GE}24\n no switchport\nip route {LAN_B} {core}\n"
    )


def _stp(ports: dict[str, tuple[str, str]]) -> dict:
    rows = [
        {"port": name, "role": role, "state": state, "inconsistent": "", "cost": 4, "bpdu_filter": False}
        for name, (role, state) in ports.items()
    ]
    instance = {"name": "VLAN0020", "mode": "rapid-pvst", "ports": rows}
    return {"running": True, "instances": [instance], "inconsistent": [], "err_disabled": {}}


SITE_STP = {
    1: _stp({f"{GE}47": ("root", "forwarding"), f"{GE}48": ("alternate", "blocking")}),
    2: _stp({f"{GE}1": ("designated", "forwarding"), f"{GE}2": ("designated", "forwarding")}),
    3: _stp({f"{GE}1": ("designated", "forwarding"), f"{GE}2": ("root", "forwarding")}),
}
UPLINK_TRACKED = [{"kind": "interface", "name": f"{GE}24", "state": "Up", "decrement": 20}]


def _site_read(
    *,
    protocol: str = "HSRP",
    states: tuple[str, str] = ("Active", "Standby"),
    gateway: bool = True,
    stp: tuple[int, ...] = (1, 2, 3),
    tracking: list[dict] | None = (),  # type: ignore[assignment]
) -> failure.Collected:
    """What was read of the site: the configurations, the spanning tree of
    the switches in ``stp`` and, with ``gateway``, the group of Dist 01
    (priority 110) and Dist 02 (priority 100). ``tracking`` ``None``: not
    collected."""
    configs = {
        1: f"hostname access\n{_trunk(f'{GE}47')}{_trunk(f'{GE}48')}",
        2: _dist_config("203.0.113.2"),
        3: _dist_config("203.0.113.6"),
        4: f"hostname core\nip route {LAN_A} 203.0.113.1\nip route {LAN_A} 203.0.113.5 250\n",
    }
    routing: dict[int, dict[str, dict]] = {host: {} for host in (1, 2, 3, 4)}
    for host in stp:
        routing[host]["spanning_tree"] = SITE_STP[host]
    if gateway:
        for host, state, priority in zip((2, 3), states, (110, 100), strict=True):
            group = {
                "protocol": protocol.lower(),
                "interface": "Vlan20",
                "group": "20",
                "state": state,
                "virtual_ip": VIP,
                "priority": priority,
                "preempt": True,
                "tracking": None if tracking is None else list(tracking),
            }
            routing[host]["gateway"] = {"groups": [group]}
    return _collected([1, 2, 3, 4], configs, routing)


DIST_01 = [failure.Failure(failure.DEVICE, node=2)]
BLOCKED_TRUNK_OPENS = f"VLAN 20: Dist 02 {GE}1 to Access 01 {GE}48, blocked now (alternate); spanning tree opens it."


@pytest.mark.parametrize(("protocol", "states"), [("HSRP", ("Active", "Standby")), ("VRRP", ("Master", "Backup"))])
def test_a_gateway_address_moves_to_the_member_that_is_left(protocol, states):
    """The flow starts behind the failed gateway: it starts at the member
    that takes the address over, and the replies come back to that one."""
    result = _simulate(_site(protocol=protocol), DIST_01, _site_read(protocol=protocol, states=states), 2, 4)
    assert _labels(result["present"]["request"]) == ["Dist 01", "Core 01"]
    assert result["result"] == "survives", result["summary"]
    assert _labels(result["simulated"]["request"]) == ["Dist 02", "Core 01"]
    assert _labels(result["simulated"]["reply"]) == ["Core 01", "Dist 02"]
    assert f"Gateway {VIP} moves to Dist 02 ({protocol} group 20, the only member left)." in result["rules"]
    # Access 01 reaches the new gateway over the trunk spanning tree blocks now.
    assert any(rule.startswith(BLOCKED_TRUNK_OPENS) for rule in result["rules"])


def test_a_standby_gateway_that_is_unhealthy_now_is_no_backup():
    result = _simulate(_site(), DIST_01, _site_read(states=("Active", "Init")), 2, 4)
    assert result["result"] == "lost", result["summary"]
    assert "Dist 02 is in state Init now and does not count as a backup" in result["summary"]


def test_a_gateway_group_whose_state_is_not_collected_is_unknown():
    result = _simulate(_site(), DIST_01, _site_read(gateway=False), 2, 4)
    assert result["result"] == "unknown", result["summary"]
    assert "no gateway group or firewall pair state" in result["summary"]
    # One member's state alone does not say what the other would do.
    read = _site_read()
    del read.routing[3]["gateway"]
    result = _simulate(_site(), DIST_01, read, 2, 4)
    assert result["result"] == "unknown", result["summary"]
    assert "the state of that group there is not collected" in result["summary"]


def test_a_gateway_that_loses_its_uplink_is_followed_both_ways_without_tracking():
    """Dist 01 keeps the address and has no other route out, or gives it up
    to Dist 02: tracking, which is not collected, decides."""
    picks = [failure.Failure(failure.INTERFACE, node=2, interface=f"{GE}24")]
    result = _simulate(_site(), picks, _site_read(tracking=None), 2, 4)
    assert result["result"] == "unknown", result["summary"]
    assert {outcome["result"] for outcome in result["outcomes"]} == {"lost", "survives"}


def test_collected_tracking_decides_that_the_gateway_moves():
    picks = [failure.Failure(failure.INTERFACE, node=2, interface=f"{GE}24")]
    result = _simulate(_site(), picks, _site_read(tracking=UPLINK_TRACKED), 2, 4)
    assert result["result"] == "survives", result["summary"]
    assert "outcomes" not in result
    assert _labels(result["simulated"]["request"]) == ["Dist 02", "Core 01"]
    moved = f"Gateway {VIP} moves to Dist 02 (HSRP group 20): Dist 01 gives it up after losing {GE}24."
    assert moved in result["rules"]


def test_spanning_tree_opens_the_blocked_trunk_when_the_other_is_lost():
    result = _simulate(_site(), _link("a1-d1"), _site_read(), 2, 4)
    assert result["result"] == "survives", result["summary"]
    assert _labels(result["simulated"]["request"]) == ["Dist 01", "Core 01"]
    assert any(rule.startswith(BLOCKED_TRUNK_OPENS) for rule in result["rules"])


def test_a_vlan_with_no_link_left_to_its_gateway_is_lost():
    sources = _site(access_to_dist2=False, dist_link=False)
    result = _simulate(sources, _link("a1-d1"), _site_read(), 2, 4)
    assert result["result"] == "lost", result["summary"]
    assert "No link that carries VLAN 20 joins Access 01 to Dist 01." in result["summary"]


def test_a_trunk_that_does_not_carry_the_vlan_is_no_backup():
    """Dist 02 still reaches Dist 01, Access 01 does not: where 192.0.2.50
    is attached is not collected, so the loss is not claimed."""
    read = _site_read()
    read.configs[1] = failure.host_config("cisco_ios", f"hostname access\n{_trunk(f'{GE}47')}{_trunk(f'{GE}48', '30')}")
    result = _simulate(_site(), _link("a1-d1"), read, 2, 4)
    assert result["result"] == "unknown", result["summary"]
    assert "VLAN 20: Access 01 no longer reaches Dist 01" in result["summary"]


def test_a_switch_on_the_only_chain_without_spanning_tree_data_is_unknown():
    result = _simulate(_site(), _link("a1-d1"), _site_read(stp=(1, 2)), 2, 4)
    assert result["result"] == "unknown", result["summary"]
    assert "the spanning tree data of Dist 02 is not collected" in result["summary"]


# Core 01 and Dist 01 joined by Po1, a routed port channel of two links.

TE = "TenGigabitEthernet1/"
STACK_PORTS = ("GigabitEthernet1/0/1", "GigabitEthernet2/0/1")


def _bundle(core_ports: tuple[str, str] = (f"{TE}1", f"{TE}2")) -> dict:
    nodes = [_node(1, "Core 01", "192.0.2.1"), _node(2, "Dist 01", "198.51.100.1")]
    blocks = {
        1: _ports(
            _block({f"{G}0": "192.0.2.1/24", "Port-channel1": "203.0.113.1/30"}, [_static(LAN_B, "203.0.113.2")]),
            *core_ports,
        ),
        2: _ports(
            _block({"Port-channel1": "203.0.113.2/30", f"{G}0": "198.51.100.1/24"}, [_static(LAN_A, "203.0.113.1")]),
            f"{TE}1",
            f"{TE}2",
        ),
    }
    edges = [_edge("po-a", 1, core_ports[0], 2, f"{TE}1"), _edge("po-b", 1, core_ports[1], 2, f"{TE}2")]
    return _sources(nodes, blocks, edges)


def _bundle_config(ports: tuple[str, str], route: str, channel: str = "") -> str:
    members = "".join(f"interface {port}\n channel-group 1 mode active\n" for port in ports)
    return f"hostname sw\n{members}interface Port-channel1\n no switchport\n{channel}ip route {route}\n"


def _channel(members: tuple[str, str]) -> dict:
    rows = [{"port": port, "flag": "P", "bundled": True} for port in members]
    return {"channels": [{"name": "Po1", "flags": "RU", "protocol": "LACP", "up": True, "members": rows}]}


def _bundle_read(
    *,
    core_ports: tuple[str, str] = (f"{TE}1", f"{TE}2"),
    core_members: tuple[str, str] = ("Te1/1", "Te1/2"),
    min_links: int = 0,
    channels: bool = True,
) -> failure.Collected:
    minimum = f" port-channel min-links {min_links}\n" if min_links else ""
    configs = {
        1: _bundle_config(core_ports, f"{LAN_B} 203.0.113.2", minimum),
        2: _bundle_config((f"{TE}1", f"{TE}2"), f"{LAN_A} 203.0.113.1"),
    }
    routing: dict[int, dict[str, dict]] = {1: {}, 2: {}}
    if channels:
        routing[1]["port_channel"] = _channel(core_members)
        routing[2]["port_channel"] = _channel(("Te1/1", "Te1/2"))
    return _collected([1, 2], configs, routing)


def test_a_port_channel_that_loses_a_member_stays_up():
    result = _simulate(_bundle(), _link("po-a"), _bundle_read(), 1, 2)
    assert result["result"] == "not_affected", result["summary"]
    assert result["simulated"] is None
    assert "Core 01: Po1 keeps 1 of 2 links (Te1/2)." in result["rules"]
    assert "Dist 01: Po1 keeps 1 of 2 links (Te1/2)." in result["rules"]


def test_a_port_channel_below_its_minimum_links_goes_down():
    """Core 01 needs two links: it shuts Po1, and Dist 01 loses the member
    that was left with it."""
    result = _simulate(_bundle(), _link("po-a"), _bundle_read(min_links=2), 1, 2)
    assert result["result"] == "lost", result["summary"]
    assert f"Core 01: Po1 goes down with {TE}1: 1 of the 2 links it needs is left." in result["rules"]
    assert f"Dist 01: Po1 goes down with {TE}2: no member is left." in result["rules"]


def test_a_port_whose_port_channel_membership_is_not_collected_is_unknown():
    result = _simulate(_bundle(), _link("po-a"), _bundle_read(channels=False), 1, 2)
    assert result["result"] == "unknown", result["summary"]
    assert "whether a port channel goes down with it is not known" in result["summary"]
    assert "the port channel data of Core 01 is not collected" in result["summary"]


STACK_MEMBER_2 = [failure.Failure(failure.MEMBER, node=1, member="2")]


def test_a_stack_that_loses_a_member_keeps_the_links_of_the_other():
    """Core 01 is a stack of two: member 2 takes its port of Po1 with it,
    member 1 carries on."""
    read = _bundle_read(core_ports=STACK_PORTS, core_members=("Gi1/0/1", "Gi2/0/1"))
    result = _simulate(_bundle(STACK_PORTS), STACK_MEMBER_2, read, 1, 2)
    assert result["result"] == "not_affected", result["summary"]
    assert "Core 01: Po1 keeps 1 of 2 links (Gi1/0/1)." in result["rules"]
    assert result["failed"] == [{"kind": "member", "node": 1, "member": "2", "label": "Core 01 stack member 2"}]


def test_a_stack_whose_other_member_is_down_now_goes_down_whole():
    sources = _bundle(STACK_PORTS)
    for port in sources["host_forwarding"][1]["interfaces"]:
        if port["name"] == STACK_PORTS[0]:
            port["enabled"] = False
    read = _bundle_read(core_ports=STACK_PORTS, core_members=("Gi1/0/1", "Gi2/0/1"))
    result = _simulate(sources, STACK_MEMBER_2, read, 1, 2)
    assert result["result"] == "lost", result["summary"]
    assert any("the whole stack is down" in rule for rule in result["rules"])


def test_a_stack_member_with_no_port_on_the_map_is_refused():
    with pytest.raises(failure.PickError):
        _simulate(_bundle(STACK_PORTS), [failure.Failure(failure.MEMBER, node=1, member="3")], _bundle_read(), 1, 2)


# Core 01 sends LAN B to 203.0.113.2, the address of a firewall pair.


def _firewalls(*, standby: bool = True, standby_links: bool = True) -> dict:
    """``standby`` false: the pair is one device on the map."""
    nodes = [_node(1, "Core 01", "192.0.2.1"), _node(2, "fw-01a" if standby else "fw-01", "203.0.113.3")]
    unit = {"port1": "203.0.113.2/29", "port2": "198.51.100.1/24"}
    blocks = {
        1: _ports(
            _block({f"{G}0": "192.0.2.1/24", "Vlan30": "203.0.113.1/29"}, [_static(LAN_B, "203.0.113.2")]),
            f"{G}2",
            f"{G}3",
        ),
        2: _block(unit, [_static(LAN_A, "203.0.113.1")]),
    }
    edges = [_edge("c-fwa", 1, f"{G}2", 2, "port1")]
    if standby:
        nodes.append(_node(3, "fw-01b", "203.0.113.4"))
        blocks[3] = _block(unit, [_static(LAN_A, "203.0.113.1")])
        if standby_links:
            edges.append(_edge("c-fwb", 1, f"{G}3", 3, "port1"))
    return _sources(nodes, blocks, edges)


def _firewalls_read(*, ready: bool | None = True, hosts: tuple[int, ...] = (1, 2, 3)) -> failure.Collected:
    access = "".join(f"interface {G}{n}\n switchport mode access\n switchport access vlan 30\n" for n in (2, 3))
    unit = f"hostname fw\nip route {LAN_A} 203.0.113.1\n"
    configs = {1: f"hostname core\n{access}ip route {LAN_B} 203.0.113.2\n", 2: unit, 3: unit}
    pair = {
        "paired": True,
        "mode": "active-passive",
        "health": "OK" if ready else "ERROR",
        "units": [
            {"name": "fw-01a", "serial": "FG-A", "role": "primary", "in_sync": True},
            {"name": "fw-01b", "serial": "FG-B", "role": "secondary", "in_sync": True},
        ],
        "standby_ready": ready,
        "in_sync": True,
        "monitored": [],
    }
    routing = {host: ({"pair": pair} if host != 1 and ready is not None else {}) for host in hosts}
    return _collected(list(hosts), {host: configs[host] for host in hosts}, routing)


FW_01A = [failure.Failure(failure.DEVICE, node=2)]


def test_the_standby_of_a_firewall_pair_takes_over():
    result = _simulate(_firewalls(), FW_01A, _firewalls_read(), 1, 2)
    assert _labels(result["present"]["request"]) == ["Core 01", "fw-01a"]
    assert result["result"] == "survives", result["summary"]
    assert _labels(result["simulated"]["request"]) == ["Core 01", "fw-01b"]
    took = f"fw-01b takes over 203.0.113.2 and the rules of fw-01a; fw-01b reported in sync on {WHEN}."
    assert took in result["rules"]


def test_a_standby_firewall_that_is_not_ready_now_is_no_backup():
    result = _simulate(_firewalls(), FW_01A, _firewalls_read(ready=False), 1, 2)
    assert result["result"] == "lost", result["summary"]
    assert "fw-01b is not ready to take over now" in result["summary"]
    assert "does not count as a backup" in result["summary"]


def test_a_firewall_pair_is_unknown_without_its_state_or_the_standby_links():
    result = _simulate(_firewalls(), FW_01A, _firewalls_read(ready=None), 1, 2)
    assert result["result"] == "unknown", result["summary"]
    assert "no gateway group or firewall pair state" in result["summary"]
    result = _simulate(_firewalls(standby_links=False), FW_01A, _firewalls_read(), 1, 2)
    assert result["result"] == "unknown", result["summary"]
    assert "fw-01b would take over, but its own connections are not collected" in result["summary"]


def test_a_firewall_pair_shown_as_one_device_is_unknown_when_it_fails():
    result = _simulate(_firewalls(standby=False), FW_01A, _firewalls_read(hosts=(1, 2)), 1, 2)
    assert result["result"] == "unknown", result["summary"]
    assert "fw-01 is a firewall pair that the map shows as one device" in result["summary"]


def test_switch_ports_of_a_configuration():
    text = (
        "interface GigabitEthernet1/0/1\n switchport mode trunk\n switchport trunk allowed vlan 10,20-22\n"
        " switchport trunk allowed vlan add 30\n channel-group 4 mode active\n"
        "interface GigabitEthernet1/0/2\n switchport access vlan 20\n spanning-tree bpdufilter enable\n"
        "interface GigabitEthernet1/0/3\n no switchport\n"
        "interface GigabitEthernet1/0/4\n switchport mode trunk\n switchport trunk allowed vlan except 5\n"
        "interface Port-channel4\n switchport mode trunk\n switchport trunk allowed vlan 20\n port-channel min-links 2\n"
        "interface Port-channel9\n vpc peer-link\n"
    )
    ports = takeover.switching(text)
    assert ports.min_links == {"port-channel4": 2} and ports.peer_links == {"port-channel9"}
    # A member carries what its port channel carries.
    assert takeover.carries(ports, "Gi1/0/1", 20) is True and takeover.carries(ports, "Gi1/0/1", 30) is False
    assert takeover.carries(ports, "Gi1/0/2", 20) is True and takeover.carries(ports, "Gi1/0/2", 1) is False
    assert takeover.carries(ports, "Gi1/0/3", 20) is False
    # Not read is not "none": an allowed list in a form that is not read, a port that is not configured.
    assert takeover.carries(ports, "Gi1/0/4", 20) is None and takeover.carries(ports, "Gi1/0/9", 20) is None
    assert takeover.filters_bpdus(ports, "Gi1/0/2") and not takeover.filters_bpdus(ports, "Gi1/0/1")
    assert [takeover.stack_member(name) for name in ("Gi2/0/14", "ge-3/0/1", "Gi0/1", "Vlan20")] == ["2", "3", "", ""]
    assert takeover.vlan_of("Vlan20") == 20 and takeover.vlan_of("Gi1/0/20") is None


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def test_api_refuses_a_request_with_no_pick_or_too_many(admin):
    none = admin.get(API)
    assert none.status_code == 400, none.text
    assert none.json()["error"]["message"] == "Pick at least one device, link, interface or stack member to fail."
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


# ── What a failure affects ───────────────────────────────────────────────────
#
# ``netcontrol.failure_impact`` and ``GET /api/topology/failure/impact``: the
# saved paths, services, sites and devices listed with their state before and
# after, for a failed device, link, site and circuit, a service with a backup
# and one without, and a user limited to some inventory groups.
#
#     LAN A - R1 --- R2 --- R4 - LAN B
#              \---- R3 ----/ \
#                               Branch 01

BRANCH = 5
PATH = {"id": 11, "name": "LAN A to LAN B", "source": SOURCE, "destination": DESTINATION, "protocol": "", "port": None}
SITE_EAST = {"id": 7, "name": "Site East"}
SITE_WEST = {"id": 8, "name": "Site West"}
MEMBERS = [
    {"site_id": 7, "host_id": 4},
    {"site_id": 7, "host_id": BRANCH},
    {"site_id": 8, "host_id": 1},
    {"site_id": 8, "host_id": 2},
    {"site_id": 8, "host_id": 3},
]
ALL_UP = dict.fromkeys(range(1, 6), "up")


def _map() -> dict:
    """The square of the path tests with Branch 01 behind R4."""
    sources = _square(back_through=3)
    graph = sources["graph"]
    sources["graph"] = {
        "nodes": [*graph["nodes"], _node(BRANCH, "Branch 01", "203.0.113.18")],
        "edges": [*graph["edges"], _edge("r4-b1", 4, f"{G}3", BRANCH, f"{G}0")],
    }
    sources["host_forwarding"][BRANCH] = _block({f"{G}0": "203.0.113.18/30"}, [])
    port = _block({f"{G}3": "203.0.113.17/30"}, [])
    for key in ("interfaces", "routes"):
        sources["host_forwarding"][4][key].extend(port[key])
    return sources


def _reach(sources: dict, picks: list[failure.Failure], *, certain: bool = True) -> failure_impact.Reach:
    tracer = failure.FailureTracer(sources, picks, failure.Collected())
    return failure_impact.reach(sources["graph"], tracer, certain=certain)


def _member(host: int, name: str, group: str = "", state: str = "up", **more) -> dict:
    return {"member_type": "host", "host_id": host, "hostname": name, "group_name": group, "state": state, **more}


def _service(service_id: int, name: str, members: list[dict], **sla) -> dict:
    targets = {"uptime_target_pct": None, "uptime_warning_pct": None, "window_days": 30, **sla}
    return {"id": service_id, "name": name, "enabled": True, "status": "up", "sla": targets, "members": members}


# ── A device ─────────────────────────────────────────────────────────────────


def test_a_failed_device_is_down_and_what_hangs_off_it_is_unreachable():
    sources = _map()
    found = _reach(sources, [failure.Failure(failure.DEVICE, node=4)])
    rows = failure_impact.device_rows(sources["graph"], found, {**ALL_UP, BRANCH: "down"})
    assert [(r["label"], r["before"], r["after"]) for r in rows] == [
        ("R4", "up", "down"),
        ("Branch 01", "down", "unreachable"),
    ]
    assert rows[0]["host_id"] == 4 and "3 of the devices" in rows[1]["reason"]


def test_a_failed_transit_device_cuts_nothing_off_and_the_saved_path_survives():
    sources = _map()
    picks = [failure.Failure(failure.DEVICE, node=2)]
    found = _reach(sources, picks)
    assert found.failed == {2} and found.cut_off == {}
    result = _simulate(sources, picks, _square_read(R1_FLOATING), 1, 4)
    row = failure_impact.path_row(PATH, result, found.failed)
    assert row is not None
    assert (row["id"], row["before"], row["after"], row["label"]) == (11, "allowed", "survives", "Survives")
    assert row["checked"] is True


def test_a_saved_path_the_failure_does_not_touch_is_not_listed():
    sources = _map()
    picks = [failure.Failure(failure.LINK_PICK, edge="r4-b1")]
    result = _simulate(sources, picks, _square_read(R1_FLOATING), 1, 4)
    assert result["result"] == "not_affected"
    assert failure_impact.path_row(PATH, result, set()) is None


def test_a_saved_path_that_ends_at_a_failed_device_is_not_a_broken_path():
    sources = _map()
    picks = [failure.Failure(failure.DEVICE, node=4)]
    result = _simulate(sources, picks, _square_read(R1_FLOATING), 1, 4)
    row = failure_impact.path_row(PATH, result, {4})
    assert row is not None and row["after"] == failure_impact.ENDS_AT_FAILED
    assert row["before"] == "allowed" and row["summary"].startswith("R4 at one end")


def test_a_saved_path_the_simulation_does_not_take_is_listed_as_not_checked():
    assert failure_impact.unsimulated(PATH) == ""
    for change in ({"destination_app": "example.com"}, {"source_user": "ada"}, {"destination": "2001:db8::10"}):
        why = failure_impact.unsimulated({**PATH, **change})
        assert why
        row = failure_impact.path_skipped({**PATH, **change}, why)
        assert row["after"] == "unknown" and row["checked"] is False and row["summary"].startswith("Not checked.")


# ── A link ───────────────────────────────────────────────────────────────────


def test_a_failed_link_cuts_off_the_smaller_side():
    sources = _map()
    found = _reach(sources, [failure.Failure(failure.LINK_PICK, edge="r4-b1")])
    assert found.failed == set() and found.cut_off == {BRANCH: 4}
    rows = failure_impact.device_rows(sources["graph"], found, ALL_UP)
    assert [(r["label"], r["before"], r["after"]) for r in rows] == [("Branch 01", "up", "unreachable")]


def test_a_failed_link_with_another_way_round_cuts_nothing_off():
    sources = _map()
    picks = [failure.Failure(failure.LINK_PICK, edge="r1-r2")]
    assert _reach(sources, picks).cut_off == {}
    result = _simulate(sources, picks, _square_read(R1_FLOATING), 1, 4)
    row = failure_impact.path_row(PATH, result, set())
    assert row is not None and (row["before"], row["after"]) == ("allowed", "survives")


def test_a_link_that_is_down_now_joined_nothing_before():
    sources = _map()
    sources["graph"]["edges"][-1]["status"] = "unreachable"
    found = _reach(sources, [failure.Failure(failure.LINK_PICK, edge="r1-r2")])
    assert found.cut_off == {}


def test_two_halves_of_the_same_size_are_each_cut_off_from_the_other():
    nodes = [_node(1, "R1", "192.0.2.1"), _node(2, "R2", "192.0.2.2")]
    blocks = {1: _block({f"{G}1": "203.0.113.1/30"}, []), 2: _block({f"{G}0": "203.0.113.2/30"}, [])}
    sources = _sources(nodes, blocks, [_edge("r1-r2", 1, f"{G}1", 2, f"{G}0")])
    found = _reach(sources, [failure.Failure(failure.LINK_PICK, edge="r1-r2")])
    assert found.cut_off == {1: 1, 2: 1}


# ── A site ───────────────────────────────────────────────────────────────────


def test_a_site_is_failed_as_one_pick_with_everything_placed_at_it():
    sources = _map()
    on_map = {node["id"] for node in sources["graph"]["nodes"]}
    # Host 99 is placed at the site and is not on the map.
    picks = failure_impact.site_failures(SITE_EAST, [4, BRANCH, 99], [], on_map)
    assert [(p.kind, p.node) for p in picks] == [("device", 4), ("device", BRANCH)]
    assert failure.pick_count(picks) == 1
    tracer = failure.FailureTracer(sources, picks, failure.Collected())
    assert failure.failed_elements(tracer) == [
        {"kind": "site", "id": 7, "label": "Site East", "parts": ["R4", "Branch 01"]}
    ]
    found = failure_impact.reach(sources["graph"], tracer)
    found.failed |= {99}
    rows = failure_impact.site_rows(
        [SITE_EAST, SITE_WEST], [*MEMBERS, {"site_id": 7, "host_id": 99}], found, ALL_UP, [7]
    )
    assert rows == [
        {
            "id": 7,
            "name": "Site East",
            "devices": 3,
            "failed": True,
            "before": {"state": "up", "devices_down": 0},
            "after": {"state": "down", "devices_down": 3},
        }
    ]
    result = _simulate(sources, picks, _square_read(R1_FLOATING), 1, 4)
    row = failure_impact.path_row(PATH, result, found.failed)
    assert row is not None and row["after"] == failure_impact.ENDS_AT_FAILED


def test_a_site_counts_as_one_of_the_four_picks_whatever_its_size():
    sources = _map()
    on_map = {node["id"] for node in sources["graph"]["nodes"]}
    picks = failure_impact.site_failures(SITE_WEST, [1, 2, 3], [], on_map)
    picks += failure_impact.site_failures(SITE_EAST, [4, BRANCH], [], on_map)
    assert len(picks) == 5 and failure.pick_count(picks) == 2
    failure.FailureTracer(sources, picks, failure.Collected())
    assert parse_picks([], [], [], wholes=1) == []
    with pytest.raises(failure.PickError):
        parse_picks(["1", "2", "3"], [], [], wholes=2)


def test_a_site_also_takes_the_circuit_end_on_a_device_placed_elsewhere():
    sources = _map()
    on_map = {node["id"] for node in sources["graph"]["nodes"]}
    ends = [
        {"site_id": 7, "host_id": 2, "interface_name": "Gi0/1"},
        {"site_id": 7, "host_id": 4, "interface_name": "Gi0/0"},  # its device is failed already
        {"site_id": 8, "host_id": 3, "interface_name": "Gi0/1"},  # another site's
    ]
    picks = failure_impact.site_failures(SITE_EAST, [4], ends, on_map)
    assert [(p.kind, p.node, p.interface) for p in picks] == [("device", 4, ""), ("interface", 2, "Gi0/1")]


def test_a_site_that_loses_one_device_is_degraded_and_one_untouched_is_not_listed():
    sources = _map()
    found = _reach(sources, [failure.Failure(failure.DEVICE, node=2)])
    rows = failure_impact.site_rows([SITE_EAST, SITE_WEST], MEMBERS, found, ALL_UP)
    assert [(r["name"], r["failed"], r["before"]["state"], r["after"]) for r in rows] == [
        ("Site West", False, "up", {"state": "degraded", "devices_down": 1})
    ]


def test_a_site_tied_to_nothing_on_the_map_is_refused():
    with pytest.raises(failure.PickError, match="Nothing on the map is tied to site Site East"):
        failure_impact.site_failures(SITE_EAST, [99], [], {1, 2, 3})


# ── A circuit ────────────────────────────────────────────────────────────────

CIRCUIT = {
    "id": 3,
    "cid": "CKT-1001",
    "terminations": [
        {"term_side": "A", "site_id": 8, "host_id": 1, "interface_name": "Gi0/1"},
        {"term_side": "Z", "provider_network_id": 1, "host_id": None, "interface_name": ""},
    ],
}


def test_a_circuit_fails_the_interface_its_termination_names():
    sources = _map()
    on_map = {node["id"] for node in sources["graph"]["nodes"]}
    picks = failure_impact.circuit_failures(CIRCUIT, on_map)
    assert picks == [failure.Failure(failure.INTERFACE, node=1, interface="Gi0/1", origin=("circuit", 3, "CKT-1001"))]
    result = _simulate(sources, picks, _square_read(R1_FLOATING), 1, 4)
    assert result["failed"] == [{"kind": "circuit", "id": 3, "label": "CKT-1001", "parts": ["R1 Gi0/1"]}]
    row = failure_impact.path_row(PATH, result, set())
    assert row is not None and (row["before"], row["after"]) == ("allowed", "survives")
    found = _reach(sources, picks)
    assert found.failed == set() and found.cut_off == {} and "gigabitethernet0/1" in found.ports[1]
    # A service that watches the circuit's interface goes down with it.
    watched = {"member_type": "interface", "host_id": 1, "hostname": "R1", "if_name": "GigabitEthernet0/1"}
    service = _service(1, "WAN", [{**watched, "group_name": "", "state": "up"}])
    rows = failure_impact.service_rows([service], found)
    assert rows[0]["after"] == "down" and rows[0]["members"][0]["label"] == "R1 GigabitEthernet0/1"


def test_a_circuit_with_no_device_and_interface_is_refused():
    loose = {"id": 4, "cid": "CKT-1002", "terminations": [{"site_id": 8, "host_id": 1, "interface_name": ""}]}
    for circuit in (loose, {"id": 5, "cid": "CKT-1003", "terminations": []}):
        with pytest.raises(failure.PickError, match="give a termination a device and an interface"):
            failure_impact.circuit_failures(circuit, {1, 2, 3, 4})


# ── Services ─────────────────────────────────────────────────────────────────


def test_a_service_with_a_backup_is_degraded_and_one_without_is_down():
    found = _reach(_map(), [failure.Failure(failure.DEVICE, node=2)])
    paired = _service(
        1,
        "Core routing",
        [_member(2, "R2", "core"), _member(3, "R3", "core")],
        uptime_target_pct=99.9,
        uptime_warning_pct=99.95,
    )
    single = _service(2, "Branch voice", [_member(2, "R2"), _member(1, "R1")], uptime_target_pct=99.9)
    untouched = _service(3, "Edge", [_member(1, "R1")])
    rows = failure_impact.service_rows([paired, single, untouched], found)
    assert [(r["name"], r["before"], r["after"], r["sla_at_risk"]) for r in rows] == [
        ("Branch voice", "up", "down", True),
        ("Core routing", "up", "degraded", False),
    ]
    down, degraded = rows
    assert down["summary"].startswith("No backup: R2 is required")
    assert "uptime target of 99.9% over 30 days" in down["summary"]
    assert degraded["summary"] == "A backup takes over: another member of core is still up."
    assert degraded["sla"]["uptime_target_pct"] == 99.9
    assert degraded["members"] == [
        {
            "type": "host",
            "label": "R2",
            "group": "core",
            "before": "up",
            "after": "down",
            "reason": "Its device is failed.",
        }
    ]


def test_a_backup_that_is_down_now_is_no_backup():
    found = _reach(_map(), [failure.Failure(failure.DEVICE, node=2)])
    service = _service(1, "Core routing", [_member(2, "R2", "core"), _member(3, "R3", "core", state="down")])
    rows = failure_impact.service_rows([service], found)
    assert rows[0]["after"] == "down"
    assert rows[0]["summary"] == "No backup is left: every member of core is down."


def test_a_service_member_that_is_cut_off_counts_as_down():
    found = _reach(_map(), [failure.Failure(failure.LINK_PICK, edge="r4-b1")])
    rows = failure_impact.service_rows([_service(1, "Branch", [_member(BRANCH, "Branch 01")])], found)
    assert rows[0]["after"] == "down"
    assert rows[0]["members"][0]["reason"] == "Its device is cut off from the rest of the map."


def test_a_disabled_service_and_a_probe_whose_device_fails():
    found = _reach(_map(), [failure.Failure(failure.DEVICE, node=2)])
    off = {**_service(1, "Off", [_member(2, "R2")]), "enabled": False}
    probe = {"member_type": "probe", "probe_id": 9, "probe_name": "DNS", "probe_host_id": 2, "group_name": ""}
    probed = _service(2, "Names", [{**probe, "state": "up"}])
    rows = failure_impact.service_rows([off, probed], found)
    assert [(r["name"], r["after"]) for r in rows] == [("Names", "unknown")]
    assert rows[0]["members"][0]["after"] == "unknown" and rows[0]["sla_at_risk"] is False


# ── A user limited to some inventory groups ──────────────────────────────────


def test_on_a_map_that_is_not_whole_a_cut_off_device_is_unknown_never_unreachable():
    sources = _map()
    found = _reach(sources, [failure.Failure(failure.LINK_PICK, edge="r4-b1")], certain=False)
    rows = failure_impact.device_rows(sources["graph"], found, ALL_UP)
    assert [(r["label"], r["after"]) for r in rows] == [("Branch 01", "unknown")]
    assert "you cannot see" in rows[0]["reason"]
    services = failure_impact.service_rows([_service(1, "Branch", [_member(BRANCH, "Branch 01")])], found)
    assert services[0]["after"] == "unknown" and services[0]["members"][0]["after"] == "unknown"
    sites = failure_impact.site_rows([SITE_EAST], MEMBERS, found, ALL_UP)
    assert sites[0]["after"] == {"state": "unknown", "devices_down": 0, "devices_unknown": 1}


IMPACT_API = "/api/topology/failure/impact"


@pytest.fixture
def estate(admin, monkeypatch) -> dict[str, int]:
    """Groups east (hosts ``a`` and ``c``) and west (host ``b``). Site Both
    holds ``a`` and ``b``, site Own holds ``c``. On the map ``a`` joins
    ``b``, ``c`` and a switch that is no inventory host; a caller limited to
    east is given the map without ``b``."""
    e: dict[str, int] = {}
    for key, name in (("east", "fi-east"), ("west", "fi-west")):
        resp = admin.post("/api/inventory", json={"name": name})
        assert resp.status_code == 201, resp.text
        e[key] = int(resp.json()["id"])
    for key, group, name, ip in (
        ("a", "east", "fi-edge-a", "192.0.2.10"),
        ("c", "east", "fi-edge-c", "192.0.2.30"),
        ("b", "west", "fi-edge-b", "198.51.100.10"),
    ):
        resp = admin.post(f"/api/inventory/{e[group]}/hosts", json={"hostname": name, "ip_address": ip})
        assert resp.status_code == 201, resp.text
        e[key] = int(resp.json()["id"])

    async def _seed() -> None:
        for site, hosts, name in (("both", ("a", "b"), "fi-site-both"), ("own", ("c",), "fi-site-own")):
            e[site] = (await db.create_geo_site(name))["id"]
            floor = await db.create_geo_floor(e[site], "floor-1")
            for host in hosts:
                await db.upsert_geo_placement(floor["id"], e[host], 0.5, 0.5)

    asyncio.run(_seed())

    async def _fake_sources(scope=None) -> dict:
        whole = scope is None or scope.unrestricted
        nodes = [_node(e["a"], "fi-edge-a", "192.0.2.10"), _node(e["c"], "fi-edge-c", "192.0.2.30")]
        nodes.append({"id": "sw-1", "label": "fi-switch", "in_inventory": False})
        edges = [_edge("a-c", e["a"], f"{G}1", e["c"], f"{G}0"), _edge("a-sw", e["a"], f"{G}2", "sw-1", "")]
        if whole:
            nodes.append(_node(e["b"], "fi-edge-b", "198.51.100.10"))
            edges.append(_edge("a-b", e["a"], f"{G}3", e["b"], f"{G}0"))
        blocks = {e["a"]: _block({f"{G}1": "203.0.113.1/30"}, []), e["c"]: _block({f"{G}0": "203.0.113.2/30"}, [])}
        return _sources(nodes, blocks, edges)

    monkeypatch.setattr(meraki_topology, "_trace_sources", _fake_sources)
    return e


def test_api_lists_what_a_failed_device_affects_for_an_administrator(admin, estate):
    resp = admin.get(f"{IMPACT_API}?device={estate['a']}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["limited"] is False and body["left_out"] == []
    assert body["failed"] == [{"kind": "device", "node": estate["a"], "label": "fi-edge-a"}]
    assert body["saved_paths"] == {
        "available": True,
        "checked": 0,
        "not_checked": 0,
        "not_affected": 0,
        "affected": [],
    }
    assert {(d["label"], d["after"]) for d in body["devices"]} == {
        ("fi-edge-a", "down"),
        ("fi-edge-b", "unreachable"),
        ("fi-edge-c", "unreachable"),
        ("fi-switch", "unreachable"),
    }
    assert [(s["name"], s["after"]["state"]) for s in body["sites"]] == [
        ("fi-site-both", "down"),
        ("fi-site-own", "down"),
    ]
    assert body["services"] == []


def test_api_refuses_no_pick_an_unknown_one_and_a_site_tied_to_nothing(admin, estate):
    assert admin.get(IMPACT_API).status_code == 400
    assert admin.get(f"{IMPACT_API}?device=424242").status_code == 400
    assert admin.get(f"{IMPACT_API}?site=424242").status_code == 404
    assert admin.get(f"{IMPACT_API}?circuit=424242").status_code == 404
    empty = asyncio.run(db.create_geo_site("fi-site-empty"))["id"]
    refused = admin.get(f"{IMPACT_API}?site={empty}")
    assert refused.status_code == 400, refused.text
    assert "Nothing on the map is tied to site fi-site-empty" in refused.json()["error"]["message"]


def test_api_answers_a_limited_user_over_what_it_may_read_and_says_what_is_left_out(admin, estate):
    limited = user_client(admin, "fi-limited", features=["topology"], read_groups=[estate["east"]])
    resp = limited.get(f"{IMPACT_API}?link=a-sw")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["limited"] is True
    assert body["saved_paths"]["available"] is False and body["saved_paths"]["affected"] == []
    assert body["left_out"] == [
        failure_impact.LEFT_OUT_PATHS,
        failure_impact.LEFT_OUT_HIDDEN,
        failure_impact.LEFT_OUT_LINKS,
        failure_impact.LEFT_OUT_SERVICES,
    ]
    # The switch loses the only link the user can see: unknown, never unreachable.
    assert [(d["label"], d["after"]) for d in body["devices"]] == [("fi-switch", "unknown")]
    assert "fi-edge-b" not in resp.text and "fi-site-both" not in resp.text

    # A device outside its groups is not on its map: the answer of one that does not exist.
    assert limited.get(f"{IMPACT_API}?device={estate['b']}").status_code == 400
    assert limited.get(f"{IMPACT_API}?link=a-b").status_code == 400
    # A site with a device it cannot read is the site that does not exist.
    assert limited.get(f"{IMPACT_API}?site={estate['both']}").status_code == 404
    own = limited.get(f"{IMPACT_API}?site={estate['own']}")
    assert own.status_code == 200, own.text
    assert own.json()["failed"] == [
        {"kind": "site", "id": estate["own"], "label": "fi-site-own", "parts": ["fi-edge-c"]}
    ]
    assert [(s["name"], s["failed"], s["after"]["state"]) for s in own.json()["sites"]] == [
        ("fi-site-own", True, "down")
    ]
    assert [(d["label"], d["after"]) for d in own.json()["devices"]] == [("fi-edge-c", "down")]
    outsider = user_client(admin, "fi-outsider", features=["inventory"])
    assert outsider.get(f"{IMPACT_API}?device={estate['a']}").status_code == 403
