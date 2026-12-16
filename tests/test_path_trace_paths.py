"""Path trace: equal-cost paths, policy-based routes, and what Plexus has
measured around the path (access ports, interface state). No network."""

from __future__ import annotations

import asyncio
import re

import pytest
from netcontrol.integrations.pathtrace.inventory import forwarding_for_host, subnets_for_host
from netcontrol.integrations.pathtrace.ios_config import POLICY_BASED_ROUTES, parse_config
from netcontrol.integrations.pathtrace.model import equal_routes, longest_route, net
from netcontrol.integrations.pathtrace.ports import Ports, across

from test_path_trace import _labels, _tracer, api  # noqa: F401 - api is a fixture

_CORE = """\
hostname core-sw1
!
interface Vlan10
 ip address 10.1.10.1 255.255.255.0
{policy}!
interface Vlan11
 ip address 10.0.1.1 255.255.255.252
!
interface Vlan12
 ip address 10.0.2.1 255.255.255.252
!
{routes}!
{extra}end
"""
_BOTH = "ip route 10.20.0.0 255.255.255.0 10.0.1.2\nip route 10.20.0.0 255.255.255.0 10.0.2.2\n"
_ROUTER = """\
hostname {name}
!
interface GigabitEthernet0/0
 ip address {uplink} 255.255.255.252
{acl}!
interface GigabitEthernet0/1
 ip address {lan}
!
ip route 10.1.0.0 255.255.0.0 {back}
{onward}!
ip access-list extended NO-WEB
 10 deny tcp any any eq 443
 20 permit ip any any
!
end
"""
_SERVERS = """\
hostname srv-sw1
!
interface Vlan31
 ip address 10.0.3.2 255.255.255.252
!
interface Vlan32
 ip address 10.0.4.2 255.255.255.252
!
interface Vlan20
 ip address 10.20.0.1 255.255.255.0
!
ip route 10.1.0.0 255.255.0.0 10.0.3.1
ip route 10.1.0.0 255.255.0.0 10.0.4.1
!
end
"""
_DENY = " ip access-group NO-WEB in\n"


def _trio(*, policy: str = "", routes: str = _BOTH, extra: str = "", acl_b: str = "", rtr_b: bool = True):
    """core-sw1 linked to rtr-a and rtr-b, each linked to srv-sw1, which
    holds the server network and has a route back over each of them."""
    configs = {
        1: _CORE.format(policy=policy, routes=routes, extra=extra),
        2: _router("rtr-a", "10.0.1.2", "10.0.3.1 255.255.255.252", "10.0.1.1", onward="10.0.3.2"),
        3: _router("rtr-b", "10.0.2.2", "10.0.4.1 255.255.255.252", "10.0.2.1", onward="10.0.4.2", acl=acl_b),
        4: _SERVERS,
    }
    names = {1: "core-sw1", 2: "rtr-a", 3: "rtr-b", 4: "srv-sw1"}
    nodes = [
        {"id": i, "label": names[i], "ip": f"192.0.2.{i}", "in_inventory": True, "device_type": "cisco_ios"}
        for i in names
    ]
    hosts = {
        i: forwarding_for_host(
            {"ip_address": f"192.0.2.{i}", "device_type": "cisco_ios"},
            [],
            None,
            [],
            config_backup={"config_text": text} if i != 3 or rtr_b else None,
        )
        for i, text in configs.items()
    }
    subnets = [s for n in nodes for s in subnets_for_host(n, hosts[n["id"]])]
    links = [
        {"id": f"lldp:{a}:{b}", "from": a, "to": b, "protocol": "lldp", "status": "up"}
        for a, b in ((1, 2), (1, 3), (2, 4), (3, 4))
    ]
    return _tracer({}, hosts=hosts, extra_nodes=nodes, extra_edges=links, subnets=subnets)


def _router(name: str, uplink: str, lan: str, back: str, *, onward: str = "", acl: str = "") -> str:
    route = f"ip route 10.20.0.0 255.255.255.0 {onward}\n" if onward else ""
    return _ROUTER.format(name=name, uplink=uplink, lan=lan, back=back, onward=route, acl=acl)


def _web(tracer, **kwargs):
    return tracer.trace("10.1.10.20", "10.20.0.10", source_node=1, protocol="tcp", port=443, **kwargs)


def _where(hop: dict, name: str) -> dict:
    return next(i for i in hop["items"] if i["where"].startswith(name))


# ── Equal-cost paths ─────────────────────────────────────────────────────────


def _route(next_hop: str, **fields) -> dict:
    return {"prefix": "10.20.0.0/24", "kind": "static", "next_hop": next_hop, "interface": "", "vrf": "", **fields}


def test_equal_routes_are_those_of_the_same_cost():
    routes = [
        _route("10.0.1.2", metric=0),
        _route("10.0.2.2"),
        _route("10.0.2.2"),  # listed twice
        _route("10.0.3.2", metric=5),
        _route("10.0.4.2", kind="dynamic"),
        _route("10.0.5.2", enabled=False),
        _route("10.0.6.2", vrf="GUEST"),
        _route("", peer="d:HUB"),
        {**_route("10.0.7.2"), "prefix": "0.0.0.0/0"},
    ]
    best, _narrower = longest_route(routes, net("10.20.0.10"), "")
    assert best is not None
    assert [r["next_hop"] for r in equal_routes(routes, best)] == ["10.0.1.2", "10.0.2.2"]
    assert equal_routes(routes, routes[7]) == [routes[7]]
    connected = _route("", kind="connected", interface="Vlan1")
    assert equal_routes([connected, {**connected, "interface": "Vlan2"}], connected) == [connected]


def test_ports_across_paths_keep_only_what_every_path_agrees_on():
    asked = (("tcp", ((1, 100),)),)
    one = Ports(asked, {"tcp": ((1, 50, "ok"), (51, 100, "blocked"))})
    two = Ports(asked, {"tcp": ((1, 20, "ok"), (21, 60, "blocked"), (61, 100, "unknown"))})
    merged = across([one, two]).segments["tcp"]
    assert merged == ((1, 20, "ok"), (21, 50, "partial"), (51, 60, "blocked"), (61, 100, "unknown"))


def test_equal_cost_paths_are_each_followed():
    result = _web(_trio())
    request = result["request"]
    assert result["verdict"] == "allowed", result["summary"]
    assert _labels(request) == ["core-sw1", "rtr-a", "srv-sw1"]
    [other] = request["paths"]
    assert other["label"] == "core-sw1 via 10.0.2.2" and other["verdict"] == "allowed"
    assert _labels(other) == ["core-sw1", "rtr-b", "srv-sw1"]
    assert request["summary"].endswith("Equal-cost paths followed: 2 (2 allowed).")
    choice = _where(request["hops"][0], "Equal-cost paths")
    assert choice["status"] == "info"
    assert "via 10.0.1.2 (the path shown); via 10.0.2.2 (allowed)" in choice["text"]
    # The request may go through rtr-b and the replies through rtr-a.
    assert result["asymmetric"]["status"] == "unknown"
    assert "may pass different devices" in result["asymmetric"]["text"]


def test_an_equal_cost_path_that_blocks_makes_the_verdict_partial():
    result = _web(_trio(acl_b=_DENY))
    request = result["request"]
    assert result["verdict"] == "partial"
    assert _labels(request) == ["core-sw1", "rtr-a", "srv-sw1"]  # the path that works is shown
    assert request["paths"][0]["verdict"] == "blocked"
    assert "1 allowed, 1 blocked" in request["summary"]
    choice = _where(request["hops"][0], "Equal-cost paths")
    assert choice["status"] == "partial" and "via 10.0.2.2 (blocked)" in choice["text"]

    # Shown also when it is the second route.
    swapped = "".join(reversed(_BOTH.splitlines(keepends=True)))
    again = _web(_trio(acl_b=_DENY, routes=swapped))
    assert again["verdict"] == "partial" and _labels(again["request"]) == ["core-sw1", "rtr-a", "srv-sw1"]


def test_an_equal_cost_path_that_is_not_decided_makes_the_verdict_unknown():
    result = _web(_trio(rtr_b=False))
    assert result["verdict"] == "unknown"
    assert _where(result["request"]["hops"][0], "Equal-cost paths")["status"] == "unknown"


def test_more_equal_cost_paths_than_are_walked_are_named():
    routes = _BOTH.splitlines(keepends=True)[0]
    routes += "".join(f"ip route 10.20.0.0 255.255.255.0 198.51.100.{n}\n" for n in range(1, 11))
    result = _web(_trio(routes=routes))
    request = result["request"]
    assert "At least 3 more were not followed." in request["summary"]
    choice = _where(request["hops"][0], "Equal-cost paths")
    assert choice["status"] == "unknown" and choice["text"].count("(not followed)") == 3


def _two_choices(denied: tuple[str, str] | None, *, uplinks: int = 2, onward: int = 2):
    """core-sw1 reaches fw1 over port1 (and port2...), and fw1 reaches
    srv-sw1 over port11 (and port12...), at equal cost. fw1 accepts every
    pair of interfaces but ``denied``."""
    ins, outs = [f"port{n}" for n in range(1, uplinks + 1)], [f"port{n}" for n in range(11, onward + 11)]
    core = "hostname core-sw1\n!\ninterface Vlan10\n ip address 10.1.10.1 255.255.255.0\n!\n"
    srv = "hostname srv-sw1\n!\ninterface Vlan20\n ip address 10.20.0.1 255.255.255.0\n!\n"
    interfaces, routes, policies = "", "", ""
    for port in [*ins, *outs]:
        n = int(port[4:])
        interfaces += (
            f'    edit "{port}"\n        set vdom "root"\n        set ip 10.0.{n}.2 255.255.255.252\n    next\n'
        )
        vlan = f"interface Vlan{100 + n}\n ip address 10.0.{n}.1 255.255.255.252\n!\n"
        if port in ins:
            core += vlan + f"ip route 10.20.0.0 255.255.255.0 10.0.{n}.2\n"
        else:
            srv += vlan + f"ip route 10.1.0.0 255.255.0.0 10.0.{n}.2\n"
            routes += (
                f"    edit {n}\n        set dst 10.20.0.0 255.255.255.0\n        set gateway 10.0.{n}.1\n"
                f'        set device "{port}"\n    next\n'
            )
    back = '    edit 1\n        set dst 10.1.0.0 255.255.0.0\n        set gateway 10.0.1.1\n        set device "port1"\n    next\n'
    for number, (a, b) in enumerate([(a, b) for a in ins for b in outs if (a, b) != denied], start=1):
        policies += (
            f'    edit {number}\n        set srcintf "{a}"\n        set dstintf "{b}"\n        set action accept\n'
            '        set srcaddr "all"\n        set dstaddr "all"\n        set schedule "always"\n        set service "ALL"\n'
            "    next\n"
        )
    fortigate = (
        f"config system interface\n{interfaces}end\nconfig router static\n{back}{routes}end\n"
        f"config firewall policy\n{policies}end\n"
    )
    devices = {
        1: ("core-sw1", "cisco_ios", core + "end\n"),
        2: ("fw1", "fortinet", fortigate),
        3: ("srv-sw1", "cisco_ios", srv + "end\n"),
    }
    nodes, hosts = [], {}
    for i, (name, kind, text) in devices.items():
        address = f"192.0.2.{i}"
        nodes.append({"id": i, "label": name, "ip": address, "in_inventory": True, "device_type": kind})
        host = {"ip_address": address, "device_type": kind}
        hosts[i] = forwarding_for_host(host, [], None, [], config_backup={"config_text": text})
    subnets = [s for n in nodes for s in subnets_for_host(n, hosts[n["id"]])]
    links = [
        {"id": f"lldp:{a}:{b}", "from": a, "to": b, "protocol": "lldp", "status": "up"} for a, b in ((1, 2), (2, 3))
    ]
    return _tracer({}, hosts=hosts, extra_nodes=nodes, extra_edges=links, subnets=subnets)


def test_two_choices_in_a_row_are_followed_in_every_combination():
    result = _web(_two_choices(None))
    assert result["verdict"] == "allowed", result["summary"]
    assert "Equal-cost paths followed: 4 (4 allowed)." in result["request"]["summary"]
    ways = [p["label"] for p in result["request"]["paths"]]
    assert len(set(ways)) == 3 and all("core-sw1 via" in w and "fw1 via" in w for w in ways)


@pytest.mark.parametrize("denied", [(a, b) for a in ("port1", "port2") for b in ("port11", "port12")])
def test_one_blocked_combination_of_two_choices_makes_the_verdict_partial(denied):
    result = _web(_two_choices(denied))
    request = result["request"]
    assert result["verdict"] == "partial", result["summary"]
    assert "Equal-cost paths followed: 4 (3 allowed, 1 blocked)." in request["summary"]
    assert request["ports"]["allowed"] == {} and request["ports"]["partial"] == {"tcp": "443"}
    if denied[0] == "port2":
        choice = _where(request["hops"][0], "Equal-cost paths")
        assert "via 10.0.2.2 (1 allowed, 1 blocked)" in choice["text"]
    [blocked] = [p for p in request["paths"] if p["verdict"] == "blocked"]
    assert f"10.0.{denied[0][4:]}.2" in blocked["label"] and f"10.0.{denied[1][4:]}.1" in blocked["label"]


def test_combinations_past_the_limit_leave_the_verdict_open():
    result = _web(_two_choices(("port3", "port13"), uplinks=3, onward=3))
    request = result["request"]
    assert result["verdict"] == "unknown", result["summary"]
    assert "Equal-cost paths followed: 8 " in request["summary"] and "At least 1 more was not" in request["summary"]
    assert len(request["paths"]) == 7 and request["ports"]["allowed"] == {}
    # Every route is on some path, so none is named as not followed; the item says paths are missing.
    choice = _where(request["hops"][0], "Equal-cost paths")
    assert choice["status"] == "unknown" and "Not every path over them was followed." in choice["text"]


def test_a_single_path_is_reported_as_before():
    result = _web(_trio(routes=_BOTH.splitlines(keepends=True)[0]))
    assert "paths" not in result["request"] and "Equal-cost" not in result["request"]["summary"]
    assert not any(i["where"] == "Equal-cost paths" for h in result["request"]["hops"] for i in h["items"])


def test_a_sweep_says_which_hop_decides_over_equal_cost_paths():
    from netcontrol.integrations.pathtrace import sweep

    tracer = _trio(acl_b=_DENY)
    row = {"org_ref": -4, "provider": "inventory", "cidr": "10.1.10.0/24", "node_id": "1", "kind": "svi", "name": "v"}
    report = sweep.run(tracer, [row], "10.20.0.10", protocol="tcp", port=443)
    [found] = report["rows"]
    assert found["verdict"] == "partial" and found["decided_by"].startswith("Equal-cost paths")


# ── Route-maps ───────────────────────────────────────────────────────────────

_APPLY = " ip policy route-map STEER\n"
_TO_A = "ip route 10.20.0.0 255.255.255.0 10.0.1.2\n"
_ACLS = """\
ip access-list extended WEB
 10 permit tcp 10.1.10.0 0.0.0.255 any eq 443
ip access-list extended SOME-HOSTS
 10 permit ip 10.1.10.0 0.0.0.31 any
!
"""


def _steered(route_map: str, **kwargs):
    return _trio(policy=_APPLY, routes=_TO_A, extra=_ACLS + route_map, **kwargs)


def test_route_maps_are_read():
    config = parse_config(
        "interface Vlan10\n ip policy route-map STEER\n!\n"
        "route-map STEER permit 20\n match length 1 200\n set ip dscp ef\n set vrf GUEST\n"
        "route-map STEER deny 5\n match ip address NEVER OTHER\n"
        "route-map STEER permit 10\n match ip address WEB\n"
        " set ip next-hop verify-availability 10.0.1.2 10 track 7\n set ip next-hop 10.0.2.2 load-share\n"
        "route-map STEER permit 30\n match ip address prefix-list PL\n set ip default next-hop 10.0.3.2\n"
        " set interface Null0\n set mystery 5\n"
    )
    assert config.interfaces[0].policy_map == "STEER" and config.notes == []
    first, second, third, fourth = config.route_maps["STEER"]
    assert (first.sequence, first.action, first.access_lists) == (5, "deny", ["NEVER", "OTHER"])
    assert second.next_hops == ["10.0.1.2", "10.0.2.2"] and second.tracks == ["7"] and second.load_share
    assert third.unresolved == ["length 1 200"] and third.vrf == "GUEST" and not third.set_unresolved
    assert fourth.unresolved == ["ip address prefix-list PL"] and fourth.default_next_hops == ["10.0.3.2"]
    assert fourth.interface == "Null0" and fourth.set_unresolved == ["mystery 5"]


@pytest.mark.parametrize("sequence", [10, 20])
@pytest.mark.parametrize("before", [True, False])
def test_a_statistics_line_is_no_route_map_entry(sequence, before):
    entry = f"route-map STEER permit {sequence}\n match ip address WEB\n set ip next-hop 10.0.2.2\n"
    option = "route-map STEER pbr-statistics\n"
    route_map = option + entry if before else entry + option
    config = parse_config("interface Vlan10\n ip policy route-map STEER\n" + route_map)
    assert [(e.sequence, e.next_hops) for e in config.route_maps["STEER"]] == [(sequence, ["10.0.2.2"])]
    result = _web(_steered(route_map, acl_b=_DENY))
    assert result["verdict"] == "blocked" and _labels(result["request"]) == ["core-sw1", "rtr-b"]


def test_a_map_with_only_a_statistics_line_is_not_defined():
    config = parse_config("interface Vlan10\n ip policy route-map STEER\nroute-map STEER pbr-statistics\n")
    assert config.route_maps == {} and config.notes == [POLICY_BASED_ROUTES]


def test_a_route_map_that_is_not_defined_stays_not_collected():
    config = parse_config("interface Vlan10\n ip policy route-map GONE\n")
    assert config.notes == [POLICY_BASED_ROUTES]


def test_a_route_map_decides_the_next_hop():
    tracer = _steered("route-map STEER permit 10\n match ip address WEB\n set ip next-hop 10.0.2.2\n")
    result = _web(tracer)
    assert result["verdict"] == "allowed", result["summary"]
    assert _labels(result["request"]) == ["core-sw1", "rtr-b", "srv-sw1"]
    assert "Route-map STEER 10" in {i["where"] for i in result["request"]["hops"][0]["items"]}
    # Another port is not matched: the route table decides.
    ssh = tracer.trace("10.1.10.20", "10.20.0.10", source_node=1, protocol="tcp", port=22)
    assert _labels(ssh["request"]) == ["core-sw1", "rtr-a", "srv-sw1"]
    note = _where(ssh["request"]["hops"][0], "Route-map STEER")
    assert note["status"] == "info" and "No entry matches" in note["text"]


def test_a_route_map_that_matches_part_of_the_source_is_partial():
    tracer = _steered("route-map STEER permit 10\n match ip address SOME-HOSTS\n set ip next-hop 10.0.2.2\n")
    result = tracer.trace("10.1.10.0/24", "10.20.0.10", source_node=1, protocol="tcp", port=443)
    assert result["verdict"] == "partial" and _labels(result["request"]) == ["core-sw1", "rtr-a", "srv-sw1"]
    assert "Part of the traffic matches" in _where(result["request"]["hops"][0], "Route-map STEER 10")["text"]


@pytest.mark.parametrize(
    "entry, status, text",
    [
        ("permit 10\n match length 1 200\n set ip next-hop 10.0.2.2\n", "unknown", "length 1 200"),
        ("permit 10\n match ip address ABSENT\n set ip next-hop 10.0.2.2\n", "unknown", "access list ABSENT"),
        ("permit 10\n match ip address WEB\n set ip next-hop 203.0.113.9\n", "unknown", "no connected network"),
        ("permit 10\n match ip address WEB\n set mystery 5\n", "unknown", "set mystery 5"),
        ("deny 10\n match ip address WEB\n", "info", "leaves the flow to the route table"),
        ("permit 10\n match ip address WEB\n set ip dscp ef\n", "info", "leaves the flow to the route table"),
        ("permit 10\n set ip default next-hop 10.0.2.2\n", "info", "default next hop is not used"),
    ],
)
def test_what_a_route_map_leaves_to_the_route_table(entry, status, text):
    result = _web(_steered("route-map STEER " + entry))
    assert _labels(result["request"]) == ["core-sw1", "rtr-a", "srv-sw1"]
    item = _where(result["request"]["hops"][0], "Route-map STEER")
    assert item["status"] == status and text in item["text"]
    assert result["verdict"] == ("unknown" if status == "unknown" else "allowed")


def test_a_default_next_hop_is_used_when_no_route_covers_the_destination():
    tracer = _trio(policy=_APPLY, routes="", extra="route-map STEER permit 10\n set ip default next-hop 10.0.2.2\n!\n")
    assert _labels(_web(tracer)["request"]) == ["core-sw1", "rtr-b", "srv-sw1"]


def test_a_route_map_to_null_drops_and_one_that_shares_the_load_is_equal_cost():
    dropped = _web(_steered("route-map STEER permit 10\n match ip address WEB\n set interface Null0\n"))
    assert dropped["verdict"] in ("blocked", "unreachable")
    shared = _web(_steered("route-map STEER permit 10\n set ip next-hop 10.0.1.2 10.0.2.2 load-share\n", acl_b=_DENY))
    assert shared["verdict"] == "partial" and len(shared["request"]["paths"]) == 1


def test_a_route_map_on_another_interface_does_not_apply():
    tracer = _steered("route-map STEER permit 10\n set ip next-hop 10.0.2.2\n")
    back = tracer.trace("10.20.0.10", "10.1.10.20", protocol="tcp", port=443)
    core = back["request"]["hops"][-1]
    assert core["label"] == "core-sw1" and not any(i["where"].startswith("Route-map") for i in core["items"])
    # The replies come in on Vlan10, where it does.
    assert any(i["where"] == "Route-map STEER 10" for i in back["reply"]["hops"][0]["items"])
    assert _labels(back["reply"]) == ["core-sw1", "rtr-b", "srv-sw1"]


def test_an_asa_policy_route_is_read():
    from netcontrol.integrations.pathtrace.asa_config import parse_config as parse_asa

    config = parse_asa(
        "interface GigabitEthernet0/1\n nameif inside\n security-level 100\n ip address 10.1.10.1 255.255.255.0\n"
        " policy-route route-map STEER\n!\n"
        "access-list WEB extended permit tcp any any eq https\n"
        "route-map STEER permit 10\n match ip address WEB\n set ip next-hop 10.0.2.2\n"
    )
    assert config.interfaces[0].policy_map == "STEER" and config.notes == []
    assert config.route_maps["STEER"][0].next_hops == ["10.0.2.2"] and config.access_lists["WEB"]


def test_an_export_remaps_the_hops_of_the_other_paths():
    from netcontrol.integrations.pathtrace.offline import export_trace

    result = _web(_trio())
    assert {h["node"] for h in result["request"]["paths"][0]["hops"]} == {1, 3, 4}
    out = export_trace(result, {"1", "3"}, {"lldp:1:2": "e2", "lldp:1:3": "e3"})
    other = out["request"]["paths"][0]["hops"]
    assert [h["node"] for h in other] == ["1", "3", None] and other[1]["edge"] == "e3"


# ── The access ports and interface state (through the API) ───────────────────


@pytest.fixture
def measured(api):  # noqa: F811
    import routes.database as db
    from netcontrol.routes.topology import invalidate_topology_cache

    async def seed() -> tuple[int, int]:
        group = await db.create_group("HQ-paths")
        core = await db.add_host(group, "core-sw1", "192.0.2.1", "cisco_ios")
        access = await db.add_host(group, "acc-sw1", "192.0.2.9", "cisco_ios")
        rtr = await db.add_host(group, "rtr-a", "192.0.2.2", "cisco_ios")
        await db.upsert_topology_link(core, "192.0.2.1", "Gi1/0/2", rtr, "192.0.2.2", "rtr-a", "Gi0/0", "lldp")
        await db.create_config_backup(None, core, _CORE.format(policy="", routes=_TO_A, extra=""))
        text = _router("rtr-a", "10.0.1.2", "10.20.0.1 255.255.255.0", "10.0.1.1")
        await db.create_config_backup(None, rtr, text)
        await db.upsert_arp_entry(core, "10.1.10.20", "02:00:5e:00:00:20", "Vlan10")
        seen = {"mac": "02:00:5e:00:00:20", "vlan": 10, "port_name": "GigabitEthernet1/0/7", "port_index": 7}
        await db.record_mac_sightings_batch(access, [{**seen, "entry_type": "dynamic", "is_uplink": False}])
        for at, octets, errors in (("2026-01-01 00:00:00", 0, 0), ("2026-01-01 00:00:10", 125_000_000, 50)):
            row = (core, 11, "Vl11", 1000, octets, 0, at, "poll")
            await db.upsert_interface_stats_batch([row])
            await db.upsert_interface_error_stats_batch(
                core, [(11, "Vl11", errors, 0, 0, 20 if errors else 0)], polled_at=at
            )
        return core, access

    core, access = asyncio.run(seed())
    invalidate_topology_cache()
    return api, core, access


_QUERY = "/api/topology/path?source=10.1.10.20&destination=10.20.0.10&protocol=tcp&port=443"


def test_api_adds_the_access_port_and_interface_state(measured):
    client, core, access = measured
    body = client.get(f"{_QUERY}&source_node={core}").json()
    assert body["verdict"] == "allowed", body
    found = body["source"]["access"]
    assert (found["host_id"], found["hostname"], found["port_name"]) == (access, "acc-sw1", "GigabitEthernet1/0/7")
    assert found["mac_address"] == "02:00:5e:00:00:20" and found["vlan"] == 10
    seen = r"acc-sw1 GigabitEthernet1/0/7, VLAN 10 \(MAC 02:00:5e:00:00:20, last seen \d{4}-\d\d-\d\d \d\d:\d\d UTC\)\."
    assert re.fullmatch(seen, found["text"])
    assert body["destination"]["access"]["text"].startswith("Not known")

    hop = body["request"]["hops"][0]
    states = {(i["direction"], i["name"]): i for i in hop["interfaces"]}
    out = states[("out", "Vlan11")]
    assert out["measured"] and out["utilization_pct"] == 10.0 and out["in_bps"] == 100_000_000
    assert out["in_errors_per_sec"] == 5.0 and out["out_drops_per_sec"] == 2.0
    assert out["polled_at"] == "2026-01-01 00:00:10"
    # The VLAN interface's traffic leaves by the switch port of the link.
    assert states[("out", "Gi1/0/2")]["measured"] is False
    assert states[("in", "Vlan10")]["measured"] is False


def test_a_network_has_no_access_port_and_a_failure_keeps_the_trace(measured, monkeypatch):
    import routes.database as db

    client, core, _access = measured
    query = _QUERY.replace("10.1.10.20", "10.1.10.0/24")
    body = client.get(f"{query}&source_node={core}").json()
    assert "access" not in body["source"] and "access" in body["destination"]

    async def broken(*_args, **_kwargs):
        raise RuntimeError("no such luck")

    monkeypatch.setattr(db, "get_interface_stats_by_hosts", broken)
    monkeypatch.setattr(db, "get_arp_table_for_host", broken)
    body = client.get(f"{_QUERY}&source_node={core}").json()
    assert body["verdict"] == "allowed" and "interfaces" not in body["request"]["hops"][0]
    assert "no such luck" not in str(body)


def test_access_ports_need_the_mac_tracking_feature(measured, monkeypatch):
    import netcontrol.routes.ipam as ipam

    async def no(_request):
        return False

    monkeypatch.setattr(ipam, "sees_mac_tracking", no)
    client, core, _access = measured
    body = client.get(f"{_QUERY}&source_node={core}").json()
    assert "access" not in body["source"] and "interfaces" in body["request"]["hops"][0]


def test_a_meraki_client_is_found_in_its_own_network(api):  # noqa: F811
    import routes.database as db
    from netcontrol.routes.path_details import _end_access

    assert api.post("/api/sources/sample").status_code == 201

    async def run() -> tuple[dict | None, dict | None, dict | None, dict | None]:
        conn = await db.get_db()
        try:
            cursor = await conn.execute("SELECT MIN(id) FROM meraki_orgs")
            org = int((await cursor.fetchone())[0])
            for network, mac, port in (("N_A", "02:00:5e:00:0a:01", "3"), ("N_B", "02:00:5e:00:0b:01", "8")):
                await conn.execute(
                    "INSERT INTO meraki_clients (org_ref, network_id, mac_address, ip_address, device_name, port_name,"
                    " vlan, last_seen) VALUES (?, ?, ?, '10.77.0.5', ?, ?, 20, '2999-01-01 00:00:00')",
                    (org, network, mac, f"{network}-ms", port),
                )
            await conn.commit()
        finally:
            await conn.close()

        class Stub:
            refs_of = {"mk:1": [(org, "d:B", "meraki")]}
            snap_nodes = {(org, "d:B"): {"site": "N_B"}}

        here = await _end_access("10.77.0.5", "mk:1", Stub(), {})  # type: ignore[arg-type]
        # A caller confined to device groups sees no Meraki client.
        scoped = await _end_access("10.77.0.5", "mk:1", Stub(), {"group_ids": frozenset({1})})  # type: ignore[arg-type]
        public = await _end_access("8.8.8.8", None, Stub(), {})  # type: ignore[arg-type]
        by_address = await _end_access("10.77.0.5", None, Stub(), {})  # type: ignore[arg-type]
        return here, scoped, public, by_address

    here, scoped, public, by_address = asyncio.run(run())
    assert here is not None and here["mac_address"] == "02:00:5e:00:0b:01" and here["port_name"] == "8"
    assert scoped is not None and scoped["text"].startswith("Not known") and not scoped["mac_address"]
    assert public is None
    assert by_address is not None and "Found by the address alone" in by_address["text"]
