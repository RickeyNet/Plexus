"""Failure simulation: a flow traced as if devices, links or interfaces were
down (docs/superpowers/specs/2026-12-29-failure-simulation-design.md).

``simulate`` traces the flow as it travels now, then again with
``FailureTracer``, a ``Tracer`` whose map has the failed links down and
whose route lookup (``Tracer._routes``) answers with the routes each device
would hold after the failure. No engine rule changes: the simulated path is
judged as a real one. The routes are worked out per device and destination
(``FailureTracer.decide``) by the design's rules:

* a device sees a local failure when its outgoing interface goes down
  or it loses the connected network holding the next hop
* static: the configured routes for the same prefix that are not in the
  table now (floating routes) replace a withdrawn one, the lowest distance
  first; a route whose next hop fails out of sight stays and the flow ends
  at the hole
* equal-cost: the withdrawn members go, the rest carry the flow; a member
  that stays and leads nowhere makes the result *survives in part*
* OSPF: shortest path over the device's link-state database, starting
  at the advertisers, used only when it gives the next hops the route
  table shows now
* BGP: the best path chosen again among the paths left, and what each
  router whose choice changed then sends its collected peers, at most
  ``BGP_ROUNDS`` rounds

A flow survives only when the path can be shown. Everything the collected
data does not decide is *unknown*, with the reason: a route learned by a
protocol that is not worked out here (``_Decision.stale``) stands while the
path over it is whole and unchanged, and makes the result unknown once the
path ends or a later device's route was replaced.

Takeovers inside a site are followed from the routing state captures
(``pathtrace.takeover`` reads them):

* port channel: a channel that loses a member stays up while a bundled
  member and its minimum number of links are left (``_settle_port``); else
  it goes down as a failed interface, with the far ends of its members
* spanning tree: two devices in a VLAN still reach each other when a chain
  of links that carry it is left, over switches whose spanning tree is
  collected and can open the ports it blocks now (``_reach``)
* HSRP, VRRP and the like: the address of a group moves to a member that
  is healthy now (``_gateway``); tracking that is not decided is followed
  both ways
* stack: a failed member (``MEMBER``) is its ports; the stack stands while
  another member is shown to be up
* firewall pair: the standby takes over when it is ready, in sync and its
  own links are on the map (``_pair``)

A standby that is unhealthy now is no backup, and what is not collected is
unknown. The six results are ``RESULTS``. Tunnels are a later step of the
design: where one would decide, the result is unknown.

A site or a circuit is failed as the devices and interfaces that belong to
it (``netcontrol.failure_impact`` names them): each such ``Failure`` carries
its ``origin``, the whole counts as one pick (``pick_count``) and is listed as
one (``failed`` of a result). ``FailureTracer.removed`` gives the devices and
links that are down, which the list of what a failure affects is built on.

What is read beyond the trace's inputs comes in ``Collected``, per inventory
host: its routing state captures (``netcontrol.routing_state``) and what
``host_config`` reads from its configuration backup. A host that is needed
and not there is named in ``Collected.wanted``; the caller loads it and asks
again (``netcontrol.routes.failure_simulation``).

Pure (no I/O). Not part of the HTML export.
"""

from __future__ import annotations

import heapq
import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from netcontrol.integrations.pathtrace import takeover
from netcontrol.integrations.pathtrace.device_config import StaticRoute
from netcontrol.integrations.pathtrace.engine import MAX_PATHS, Tracer, _Arrival, _Walk
from netcontrol.integrations.pathtrace.model import (
    ALLOWED,
    BLOCKED,
    INFO,
    LINK,
    NOTE,
    OK,
    PARTIAL,
    ROUTE,
    UNKNOWN,
    UNREACHABLE,
    Network,
    contains,
    equal_routes,
    interface_key,
    item,
    longest_route,
    net,
)
from netcontrol.integrations.pathtrace.platforms import platform_of
from netcontrol.integrations.pathtrace.route_tables import (
    EMPTY_CAPTURE,
    NOT_RECOGNISED,
    TRUNCATED,
    route_entry,
    vrf_name,
)

__all__ = [
    "CIRCUIT",
    "DEVICE",
    "INTERFACE",
    "LINK_PICK",
    "MAX_ELEMENTS",
    "MEMBER",
    "RESULTS",
    "SITE",
    "Collected",
    "Failure",
    "FailureTracer",
    "HostConfig",
    "PickError",
    "bgp_settings",
    "failed_elements",
    "host_config",
    "pick_count",
    "simulate",
]
DEVICE, LINK_PICK, INTERFACE, MEMBER = "device", "link", "interface", "member"
# What a failure can be part of (``Failure.origin``).
SITE, CIRCUIT = "site", "circuit"
MAX_ELEMENTS = 4
BGP_ROUNDS = 8
# The routers one BGP prefix is worked out over.
MAX_SPEAKERS = 64
NOT_AFFECTED, SURVIVES, IN_PART, BLOCKED_NEW, LOST, UNDECIDED = (
    "not_affected",
    "survives",
    "survives_in_part",
    "blocked",
    "lost",
    "unknown",
)
# Result -> what it is called. The worse of a flow's two directions is its
# result, ranked as a trace ranks its verdicts.
RESULTS: dict[str, str] = {
    NOT_AFFECTED: "Not affected",
    SURVIVES: "Survives",
    IN_PART: "Survives in part",
    BLOCKED_NEW: "Blocked on the new path",
    LOST: "Lost",
    UNDECIDED: "Unknown",
}
_RANK = {NOT_AFFECTED: 0, SURVIVES: 1, IN_PART: 2, UNDECIDED: 3, BLOCKED_NEW: 4, LOST: 4}
_OF_VERDICT = {ALLOWED: SURVIVES, PARTIAL: IN_PART, BLOCKED: BLOCKED_NEW, UNREACHABLE: LOST, UNKNOWN: UNDECIDED}
SIMULATION = "Failure simulation"
SETTLED = (
    "This is the state after the network has settled. How long the change takes, what is dropped meanwhile, "
    "whether connections that are open survive and whether the remaining path has the capacity are not predicted."
)
_SIMULATED = "simulated"
_WAS_DOWN = "was_down"
_DEFAULT_LOCAL_PREF = 100
_OSPF_DISTANCE = 110
_ORIGINS = {"i": 0, "e": 1, "?": 2}
_COLLECT = "Collect its routing state (Sources > All other devices (SSH) > Collect)."
# The platforms whose configuration says ``switchport`` and ``channel-group``.
_SWITCHPORT_PLATFORMS = ("ios", "eos", "nxos")
_NOT_PREDICTED = "One path that remains is shown; the tree spanning tree settles on is not predicted."


class PickError(ValueError):
    """A failure pick that names nothing on the map, or too many."""


@dataclass(frozen=True)
class Failure:
    """One element of a failure set: a device (``node``), a link of the map
    (``edge``, its id), an interface of a device (``node``, ``interface``)
    or a member of a stack (``node``, ``member``, its number): the ports of
    that member, not the whole stack. ``origin``: the site or circuit it is
    failed as part of, ``(SITE or CIRCUIT, its id, its name)``; every
    failure of one origin is one pick."""

    kind: str
    node: Any = None
    edge: Any = None
    interface: str = ""
    member: str = ""
    origin: tuple = ()


def pick_count(failures: Iterable[Failure]) -> int:
    """How many picks a failure set is: a site or a circuit counts as one,
    whatever belongs to it."""
    rows = list(failures)
    return sum(1 for f in rows if not f.origin) + len({f.origin for f in rows if f.origin})


@dataclass
class HostConfig:
    """What a host's configuration backup says that a failure needs: every
    static route, also the ones not in the route table now, the routing
    protocols it runs and its BGP settings (``bgp_settings``; ``None`` on a
    platform they are not read from), and its switch ports (``switching``;
    ``None`` on a platform they are not read from)."""

    statics: list[StaticRoute] = field(default_factory=list)
    routing: list[str] = field(default_factory=list)
    tracking_read: bool = False
    bgp: dict[str, Any] | None = None
    captured_at: str = ""
    ospf_limits: bool = False
    distance_changed: bool = False
    switching: takeover.Switching | None = None

    def static_of(self, route: dict) -> StaticRoute | None:
        prefix, hop, vrf = net(route.get("prefix")), str(route.get("next_hop") or ""), str(route.get("vrf") or "")
        for static in self.statics:
            if (
                net(static.prefix) == prefix
                and vrf_name(static.vrf) == vrf
                and static.next_hop == hop
                and (
                    not static.interface
                    or (hop and not route.get("interface"))
                    or interface_key(static.interface) == interface_key(route.get("interface") or "")
                )
            ):
                return static
        return None


@dataclass
class Collected:
    """Per inventory host id: ``routing`` (kind -> ``{"status", "reason",
    "truncated", "data", "captured_at"}``; a host with no capture has an
    empty entry) and ``configs`` (``None``: no backup, or a platform whose
    configuration is not read). ``wanted``: the hosts a simulation needed
    and found in neither."""

    routing: dict[int, dict[str, dict]] = field(default_factory=dict)
    configs: dict[int, HostConfig | None] = field(default_factory=dict)
    wanted: set[int] = field(default_factory=set)
    # The trace with nothing failed, kept between two calls of ``simulate``.
    present: dict[str, Any] | None = None
    present_key: tuple = ()

    def has(self, host_id: int) -> bool:
        return host_id in self.routing and host_id in self.configs


# ── The configuration ────────────────────────────────────────────────────────
_NEIGHBOR_POLICIES = ("route-map", "prefix-list", "filter-list", "distribute-list")
_BGP_NOT_MODELLED = {
    "maximum-paths": "BGP multipath",
    "aggregate-address": "a BGP aggregate",
    "advertise-map": "conditional advertisement",
}
_BGP_NOT_MODELLED_PAIRS = {
    ("bgp", "confederation"): "a BGP confederation",
    ("bgp", "bestpath"): "a changed best path comparison",
    ("bgp", "additional-paths"): "BGP additional paths",
}


def bgp_settings(text: str) -> dict[str, Any]:
    """The BGP settings of an IOS-style configuration that change which path
    is chosen or sent, for the global IPv4 table: per neighbor (or peer
    group) the policies applied in each direction and next-hop-self, whether
    any neighbor is a route reflector client, the default local preference,
    whether MED is always compared, and what is configured that the
    simulation does not model (``unsupported``)."""
    found: dict[str, Any] = {
        "policies": {},
        "next_hop_self": [],
        "groups": {},
        "clients": [],
        "local_pref": _DEFAULT_LOCAL_PREF,
        "always_med": False,
        "unsupported": [],
    }

    def unsupported(name: str) -> None:
        if name not in found["unsupported"]:
            found["unsupported"].append(name)

    inside, family = False, True
    for line in text.replace("\r", "").splitlines():
        if not line.strip() or line.lstrip().startswith("!"):
            continue
        if not line[0].isspace():
            inside, family = line.lower().startswith("router bgp"), True
            continue
        if not inside:
            continue
        words = line.split()
        low = [w.lower() for w in words]
        if low[0] == "address-family":
            family = low[1:2] == ["ipv4"] and "vrf" not in low and "multicast" not in low
            continue
        if low[0] == "exit-address-family":
            family = True
            continue
        if not family:
            continue
        if low[0] == "neighbor" and len(words) >= 3:
            peer, rest = words[1], low[2:]
            if rest[0] == "peer-group" and len(words) > 3:
                found["groups"][peer] = words[3]
            elif rest[:2] == ["peer", "group"] and len(words) > 4:
                found["groups"][peer] = words[4]
            elif rest[0] in _NEIGHBOR_POLICIES and len(words) > 4 and low[-1] in ("in", "out"):
                found["policies"].setdefault(peer, {})[low[-1]] = f"{rest[0]} {words[3]}"
            elif rest[0] == "weight":
                found["policies"].setdefault(peer, {}).setdefault("in", "a neighbor weight")
            elif rest[0] == "next-hop-self":
                found["next_hop_self"].append(peer)
            elif rest[0] == "route-reflector-client":
                found["clients"].append(peer)
            elif rest[0] in ("default-originate", "advertise-map", "allowas-in", "local-as"):
                unsupported(f"neighbor {rest[0]}")
        elif low[:3] == ["bgp", "default", "local-preference"] and len(low) > 3 and low[3].isdigit():
            found["local_pref"] = int(low[3])
        elif low[:2] == ["bgp", "always-compare-med"]:
            found["always_med"] = True
        elif low[0] in _BGP_NOT_MODELLED:
            unsupported(_BGP_NOT_MODELLED[low[0]])
        elif tuple(low[:2]) in _BGP_NOT_MODELLED_PAIRS:
            unsupported(_BGP_NOT_MODELLED_PAIRS[tuple(low[:2])])  # type: ignore[index]
    return found


def _neighbor_setting(settings: dict[str, Any], peer: str) -> tuple[str, ...]:
    """The names a neighbor's settings stand under: its own, then its peer group's."""
    group = settings["groups"].get(peer)
    return (peer, group) if group else (peer,)


def _policy(settings: dict[str, Any], peer: str, direction: str) -> str:
    for name in _neighbor_setting(settings, peer):
        policy = (settings["policies"].get(name) or {}).get(direction)
        if policy:
            return str(policy)
    return ""


def host_config(device_type: str, config_text: str) -> HostConfig | None:
    """``HostConfig`` of a configuration backup; ``None`` when it is empty or
    its platform's configuration is not read."""
    platform = platform_of(device_type)
    if platform.config is None or not str(config_text or "").strip():
        return None
    config = platform.config(config_text)
    return HostConfig(
        statics=list(config.static_routes),
        routing=list(config.routing),
        tracking_read=config.tracking_read,
        ospf_limits=any(
            word in config_text.lower() for word in ("virtual-link", "sham-link", "filter-list", "summary-address")
        )
        or any(
            line.strip().lower().startswith("area ") and " range " in line.lower() for line in config_text.splitlines()
        ),
        distance_changed=any(line.strip().lower().startswith("distance ") for line in config_text.splitlines()),
        # The neighbor statements of IOS, IOS-XE and EOS; the other platforms nest them.
        bgp=bgp_settings(config_text) if platform.key in ("ios", "eos") else None,
        switching=takeover.switching(config_text) if platform.key in _SWITCHPORT_PLATFORMS else None,
    )


# ── OSPF ─────────────────────────────────────────────────────────────────────

_Vertex = tuple[str, str]
_Cost = tuple[int, int, int]  # intra, inter, E1, E2; type 2 metric; cost including the internal path
_Paths = dict[str, tuple[_Cost, set[tuple[str, str]]]]


def _address(text: Any) -> ipaddress.IPv4Address | None:
    try:
        return ipaddress.IPv4Address(str(text or "").strip())
    except ValueError:
        return None


def _stub(link: dict) -> str:
    """The network of a stub link of a router entry (its id and mask)."""
    try:
        return str(ipaddress.IPv4Network(f"{link.get('id')}/{link.get('data')}", strict=False))
    except ValueError:
        return ""


def _shortest(
    area: dict,
    externals: list[dict],
    prefix: str,
    dead_ips: set[str],
    fallen: set[str],
    dead_routers: set[str],
    lost_stubs: list[tuple[set[str], set[str]]],
) -> _Paths | str:
    """Each router's shortest paths to ``prefix`` inside one area:
    ``(cost, {(next hop address, router's interface address)})``, or why the area cannot
    be modelled. Left out: the routers ``dead_routers``, those with an address
    in ``fallen`` (the addresses of failed devices), every link out of an
    address in ``dead_ips`` and, per ``(a device's addresses, the networks of
    its interfaces that are down)`` of ``lost_stubs``, that router's stub
    networks. A link counts when both ends report it."""
    routers: dict[str, list[dict]] = {}
    stubs: dict[str, list[tuple[str, int]]] = {}
    for entry in area.get("routers") or []:
        rid = str(entry.get("id") or "")
        links = [link for link in entry.get("links") or [] if isinstance(link, dict)]
        if any(link.get("type") == "virtual" for link in links):
            return "a virtual link is in use"
        own = {str(link.get("data") or "") for link in links if link.get("type") != "stub"} | {rid}
        if rid in dead_routers or own & fallen:
            continue
        gone: set[str] = set()
        for addresses, lost in lost_stubs:
            if own & addresses:
                gone |= lost
        routers[rid] = [
            link
            for link in links
            if link.get("type") != "stub" and link.get("metric") is not None and link.get("data") not in dead_ips
        ]
        down_here = [_address(a) for a in own & dead_ips]
        stubs[rid] = []
        for link in links:
            network = _stub(link) if link.get("type") == "stub" and link.get("metric") is not None else ""
            if not network or network in gone:
                continue
            if any(a is not None and a in ipaddress.IPv4Network(network) for a in down_here):
                continue  # the network of a point-to-point interface that is down
            stubs[rid].append((network, int(link["metric"])))
    networks: dict[str, tuple[str, list[str]]] = {}
    for entry in area.get("networks") or []:
        attached = [
            rid
            for rid in entry.get("attached") or []
            if rid in routers and any(x["type"] == "transit" and x.get("id") == entry.get("id") for x in routers[rid])
        ]
        if attached:
            networks[str(entry.get("id"))] = (str(entry.get("prefix") or ""), attached)

    def back(other: str, name: str, link: dict) -> str | None:
        """The address ``other`` reports on its point-to-point link to
        ``name`` (in the subnet of ``link`` when it is numbered); ``None``
        when it reports none."""
        reverse = [x for x in routers[other] if x["type"] == "point-to-point" and x.get("id") == name]
        if not reverse:
            return None
        here = _address(link.get("data"))
        subnets = [ipaddress.IPv4Network(n) for n, _m in stubs[name]]
        subnet = max((s for s in subnets if here is not None and here in s), key=lambda s: s.prefixlen, default=None)
        if subnet is None:
            return str(reverse[0].get("data") or "")
        for found in reverse:
            address = _address(found.get("data"))
            if address is not None and address in subnet:
                return str(address)
        return None

    def edges(vertex: _Vertex) -> Iterable[tuple[_Vertex, int, str, str]]:
        """``(next vertex, cost, its address towards this one, this router's
        address on the link)``."""
        kind, name = vertex
        if kind == "n":
            for rid in networks[name][1]:
                on = next(x for x in routers[rid] if x["type"] == "transit" and x.get("id") == name)
                yield ("r", rid), 0, str(on.get("data") or ""), ""
            return
        for link in routers[name]:
            if link["type"] == "point-to-point" and link.get("id") in routers:
                address = back(str(link["id"]), name, link)
                if address is not None:
                    yield ("r", str(link["id"])), int(link["metric"]), address, str(link.get("data") or "")
            elif link["type"] == "transit" and name in networks.get(str(link.get("id")), ("", []))[1]:
                yield ("n", str(link["id"])), int(link["metric"]), "", str(link.get("data") or "")

    # Run once backwards, so each router can choose all its first hops
    # using its own outgoing cost, including asymmetric links.
    reverse: dict[_Vertex, list[tuple[_Vertex, int]]] = {}
    vertices = [("r", rid) for rid in routers] + [("n", name) for name in networks]
    for vertex in vertices:
        for other, weight, _, _ in edges(vertex):
            reverse.setdefault(other, []).append((vertex, weight))
    dist: dict[_Vertex, _Cost] = {}
    heap: list[tuple[_Cost, _Vertex]] = []

    def offer(vertex: _Vertex, cost: _Cost) -> None:
        if vertex not in dist or cost < dist[vertex]:
            dist[vertex] = cost
            heapq.heappush(heap, (cost, vertex))

    for rid, advertised in stubs.items():
        for network, metric in advertised:
            if network == prefix:
                offer(("r", rid), (0, 0, metric))
    for name, (network, _) in networks.items():
        if network == prefix:
            offer(("n", name), (0, 0, 0))
    for entry in [*area.get("summaries", []), *area.get("nssa_externals", []), *externals]:
        if entry.get("prefix") != prefix:
            continue
        rid = str(entry.get("adv_router") or "")
        if rid not in routers:
            if rid not in dead_routers and not any(r.get("id") == rid for r in area.get("routers", [])):
                return "the path to an advertising border router is not collected"
            continue
        metric = entry.get("metric")
        if metric is None or entry.get("forward") not in ("", None, "0.0.0.0"):  # nosec B104 - an OSPF forwarding address, not a socket bind
            return "the advertised metric or forwarding address cannot be resolved"
        if "metric_type" not in entry:
            offer(("r", rid), (1, 0, metric))
        elif entry["metric_type"] == 1:
            offer(("r", rid), (2, 0, metric))
        elif entry["metric_type"] == 2:
            offer(("r", rid), (3, metric, 0))
        else:
            return "the external metric type is not collected"
    while heap:
        cost, vertex = heapq.heappop(heap)
        if cost != dist[vertex]:
            continue
        for other, more in reverse.get(vertex, []):
            offer(other, (cost[0], cost[1], cost[2] + more))
    paths: _Paths = {}
    for rid in routers:
        vertex = ("r", rid)
        if vertex not in dist:
            continue
        cost = dist[vertex]
        hops: set[tuple[str, str]] = set()
        for other, more, there, here in edges(vertex):
            if dist.get(other) != (cost[0], cost[1], cost[2] - more):
                continue
            if other[0] == "n":
                hops.update(
                    (ip, here) for peer, _, ip, _ in edges(other) if peer != vertex and dist.get(peer) == dist[other]
                )
            else:
                hops.add((there, here))
        if hops:
            paths[rid] = (cost, hops)
    return paths


# ── The routes of one device after the failure ───────────────────────────────


@dataclass
class _Decision:
    """The routes a device holds for one destination after the failure."""

    routes: list[dict]
    # What the rules did here, as the path's summary lists it.
    notes: list[str] = field(default_factory=list)
    # A route was withdrawn or replaced.
    changed: bool = False
    # The route in use is not decided: the walk ends here as unknown.
    unknown: str = ""
    # The route in use stands only while the path over it is whole and no
    # later device's route was replaced: else the walk is unknown, for this reason.
    stale: str = ""


def _protocol(route: dict) -> str:
    kind, source = str(route.get("kind") or ""), str(route.get("source") or "").lower()
    if kind in ("static", "default"):
        return "static"
    if kind == "dynamic" and source.startswith("ospfv3"):
        return "other"
    if kind == "dynamic" and source.startswith("ospf"):
        return "ospf"
    if kind == "dynamic" and source.startswith("bgp"):
        return "bgp"
    return "other" if kind == "dynamic" else "fixed"


def _way(route: dict) -> str:
    hop, name = str(route.get("next_hop") or ""), str(route.get("interface") or "")
    if hop and name:
        return f"via {hop} on {name}"
    return f"via {hop}" if hop else f"out of {name}" if name else "with no next hop"


def _distance(route: dict) -> int:
    value = route.get("distance")
    if isinstance(value, int):
        return value
    return {"connected": 0, "static": 1, "default": 1}.get(str(route.get("kind")), 120)


def _bgp_distance(path: dict, distance: int | None) -> int:
    return distance if isinstance(distance, int) else 200 if path.get("internal") else 20


def _same(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    return all(
        a.get(k) == b.get(k) for k in ("next_hop", "frm", "as_path", "metric", "local_pref", "origin", "internal")
    )


def _member_ports(sources: dict[str, Any], node: Any, member: str) -> tuple[list[str], list[str], bool]:
    """``(the ports of stack member ``member`` of a device, the ports of its
    other members, whether one of those is up now)``, from the device's
    collected interfaces and the links of the map."""
    block = (sources.get("host_forwarding") or {}).get(node)
    names: dict[str, bool] = {}
    for interface in (block or {}).get("interfaces") or [] if isinstance(block, dict) else []:
        if isinstance(interface, dict) and not interface.get("of") and takeover.stack_member(interface.get("name")):
            names[str(interface["name"])] = bool(interface.get("enabled", True))
    for edge in sources["graph"].get("edges") or []:
        for end, port in (
            (edge.get("from"), edge.get("source_interface")),
            (edge.get("to"), edge.get("target_interface")),
        ):
            if end == node and takeover.stack_member(port):
                known = {interface_key(name) for name in names}
                if interface_key(str(port)) not in known:
                    names[str(port)] = not Tracer._down(edge)
    mine = sorted(name for name in names if takeover.stack_member(name) == member)
    others = sorted(name for name in names if takeover.stack_member(name) != member)
    return mine, others, any(names[name] for name in others)


class _NotDecided(Exception):
    """A BGP prefix that the collected data does not decide."""


class FailureTracer(Tracer):
    """A tracer over the map with ``failures`` applied."""

    def __init__(
        self, sources: dict[str, Any], failures: list[Failure], collected: Collected, choices: dict | None = None
    ) -> None:
        if not failures:
            raise PickError("Pick at least one device, link, interface or stack member to fail.")
        if pick_count(failures) > MAX_ELEMENTS:
            raise PickError(
                f"At most {MAX_ELEMENTS} devices, links, interfaces or stack members can be failed together."
            )
        graph = sources["graph"]
        self.captures = sources.get("route_captures")
        self.dates: set[str] = set()
        self.choices = dict(choices or {})
        self.alternatives: list[dict] = []
        self.assumptions: list[str] = []
        self.rules: list[str] = []
        known = {n["id"]: n for n in graph.get("nodes") or [] if isinstance(n, dict)}
        for failure in failures:
            if failure.kind not in (DEVICE, INTERFACE, LINK_PICK, MEMBER):
                raise PickError("Pick a device, link, interface or stack member.")
            if failure.kind in (DEVICE, INTERFACE, MEMBER) and failure.node not in known:
                raise PickError("A device picked to fail is not on the map.")
        # Read while the base class builds its indexes (``forwarding``).
        self.failed_nodes: set[Any] = {f.node for f in failures if f.kind == DEVICE}
        # A stack member is its ports; with no other member up, the whole stack.
        down: list[tuple[Any, str]] = [(f.node, f.interface) for f in failures if f.kind == INTERFACE]
        alone: dict[Any, str] = {}
        for failure in failures:
            if failure.kind != MEMBER:
                continue
            name = str(known[failure.node].get("label") or failure.node)
            mine, others, up = _member_ports(sources, failure.node, str(failure.member).strip())
            if not mine:
                raise PickError(f"{name} has no port of stack member {failure.member or '(none)'} on the map.")
            if others and not up:
                self.failed_nodes.add(failure.node)
                self.rules.append(
                    f"{name}: no port of another stack member is up now, so no member is left to take over: "
                    "the whole stack is down."
                )
                continue
            if not others:
                alone[failure.node] = (
                    f"no port of another stack member of {name} is collected, so whether a member is left to "
                    "take over is not known"
                )
            down.extend((failure.node, port) for port in mine)
        links = {str(f.edge) for f in failures if f.kind == LINK_PICK}
        ports = {
            (node, interface_key(name))
            for node, name in down
            if not interface_key(name).startswith(("vlan", "loopback", "tunnel", "irb", "svi")) and "." not in name
        }
        self._cut: list[dict] = []
        self._extra_down: set[int] = set()
        edges: list[dict] = []
        found: set[str] = set()
        for edge in graph.get("edges") or []:
            a, b = edge.get("from"), edge.get("to")
            picked = str(edge.get("id")) in links
            if picked:
                found.add(str(edge.get("id")))
            on_port = any(
                name and (node, interface_key(str(name))) in ports
                for node, name in ((a, edge.get("source_interface")), (b, edge.get("target_interface")))
            )
            if picked or on_port or a in self.failed_nodes or b in self.failed_nodes:
                edge = {**edge, "status": "failed", _SIMULATED: True, _WAS_DOWN: Tracer._down(edge)}
                self._cut.append(edge)
            edges.append(edge)
        if links - found:
            raise PickError("A link picked to fail is not on the map.")
        super().__init__(
            {**graph, "edges": edges},
            sources["snapshots"],
            sources["clouds"],
            sources["host_forwarding"],
            sources["subnets"],
            placements=sources.get("placements"),
        )
        self.collected = collected
        self.failures = list(failures)
        # Device -> the keys of its interfaces that are down, and the devices
        # that lose something they may or may not see go, with why.
        self.lost_ports: dict[Any, set[str]] = {}
        self.unsure: dict[Any, str] = dict(alone)
        # Why no OSPF or BGP route can be worked out anew (``""``: it can).
        self.poison = ""
        # The ports with no address that went down, until ``_settle`` says
        # what goes with each; the links of a port channel that stays up
        # (link id -> the id they are compared by).
        self._loose: list[tuple[Any, str]] = []
        self._settled: set[tuple[Any, str]] = set()
        self.bundles: dict[Any, Any] = {}
        self._kept: dict[tuple[Any, str], str] = {}
        self._gateways: dict[str, tuple[str, Any, str]] = {}
        self._stays: dict[str, str] = {}
        self._reached: dict[tuple, tuple[dict[Any, list[dict]], dict[Any, str]]] = {}
        self._segments: dict[tuple, tuple[str, str]] = {}
        self._joins: dict[tuple, tuple[str, str] | None] = {}
        self._layer2: dict[Any, list[dict]] | None = None
        # Set while a hop is walked: something of the simulation decided its way on.
        self._hop_changed = False
        for node, name in down:
            self._fail_interface(node, name)
        for node in self.failed_nodes:
            if self._real(node)[0] is None:
                self.poison = (
                    f"the addresses of {self.label(node)} are not collected, so which router of the routing "
                    "protocols it is is not known"
                )
        for edge in list(self._cut):
            a, b = edge.get("from"), edge.get("to")
            for end, port, other in ((a, edge.get("source_interface"), b), (b, edge.get("target_interface"), a)):
                if end not in self.failed_nodes and end in self.nodes and other in self.nodes:
                    if port and interface_key(str(port)) in self.lost_ports.get(end, set()):
                        continue
                    direct = str(edge.get("protocol") or "").lower() in ("cdp", "lldp")
                    self._lose(end, str(port or ""), other, direct)
        self._settle()
        if self.unsure and not self.poison:
            self.poison = next(iter(self.unsure.values()))
        self._decisions: dict[tuple, _Decision] = {}
        self._deciding: set[tuple] = set()
        self._bgp_results: dict[tuple, dict[Any, tuple[dict | None, dict | None]] | str] = {}
        self._areas: dict[tuple, _Paths | str] = {}
        self._reaching: set[tuple] = set()
        self._dead_sets: tuple[set[str], set[str], list[tuple[set[str], set[str]]]] | None = None
        # Filled while a walk is at a device, read when the hop is done.
        self._pending: list[_Decision] = []
        self._stale: dict[int, str] = {}
        self._changed: set[int] = set()
        self.touched: set[int] = set()
        self.incomplete: set[str] = set()

    # ── What is down ───────────────────────────────────────────────────────
    def removed(self) -> tuple[set[Any], set[str], dict[Any, set[str]]]:
        """``(the devices that are down, the ids of the links that go down,
        device -> the ``interface_key`` of each of its interfaces that goes
        down)`` with what was failed."""
        ports = {node: set(keys) for node, keys in self.lost_ports.items() if keys}
        return set(self.failed_nodes), {str(edge.get("id")) for edge in self._cut}, ports

    def _choice(self, key: tuple, yes: str, no: str) -> bool:
        """Keep one decision consistent across both walks; replay its other
        outcome with exactly the preceding decisions, bounded by MAX_PATHS."""
        if key not in self.choices:
            if len(self.alternatives) < MAX_PATHS:
                self.alternatives.append({**self.choices, key: True})
            self.choices[key] = False
        assumption = yes if self.choices[key] else no
        if assumption not in self.assumptions:
            self.assumptions.append(assumption)
        return self.choices[key]

    def _down(self, edge: dict) -> bool:  # type: ignore[override]
        # Also asked while the base class builds its indexes.
        return Tracer._down(edge) or id(edge) in self.__dict__.get("_extra_down", ())

    def _say(self, text: str) -> None:
        if text and text not in self.rules:
            self.rules.append(text)

    def _real(self, gid: Any) -> tuple[dict | None, int | None]:
        return Tracer.forwarding(self, gid)

    def forwarding(self, gid: Any) -> tuple[dict | None, int | None]:
        found = Tracer.forwarding(self, gid)
        if found[0] is None and gid in self.failed_nodes:
            return {}, None  # a hop of its own (``_device``), not one passed over
        return found

    def _cloud_of(self, gid: Any) -> Any:
        return None if gid in self.failed_nodes else super()._cloud_of(gid)

    def _cloud(self, at: _Arrival, walk: _Walk, adapter: Any, node_id: str) -> _Arrival | None:
        # A single adapter call can cross several nodes without calling
        # _device or _link. Stop at the first segment we cannot reproduce.
        start = len(walk.hops)
        following = super()._cloud(at, walk, adapter, node_id)
        for index in range(start, len(walk.hops)):
            hop = walk.hops[index]
            if hop["node"] in self.failed_nodes or (
                hop["edge"] is not None and any(e.get("id") == hop["edge"] for e in self._cut)
            ):
                del walk.hops[index + 1 :]
                hop["items"] = []
                self._end_hop(
                    walk,
                    hop,
                    UNKNOWN,
                    f"The cloud path to {hop['label']} uses a failed device or attachment. Cloud failover is not known.",
                )
                return None
        return following

    def _modelled(self, gid: Any) -> bool:
        """An inventory host whose block is built from its own route table."""
        return isinstance(gid, int) and isinstance(self.host_forwarding.get(gid), dict) and self._real(gid)[1] is None

    def _interfaces(self, gid: Any) -> list[dict]:
        return [i for i in (self._real(gid)[0] or {}).get("interfaces") or [] if isinstance(i, dict)]

    def _addresses(self, gid: Any) -> set[str]:
        found = {str(i.get("ip")) for i in self._interfaces(gid) if i.get("ip")}
        if isinstance(gid, int) and (self.nodes.get(gid) or {}).get("ip"):
            found.add(str(self.nodes[gid]["ip"]))
        return found

    def _fail_interface(self, gid: Any, name: str) -> None:
        key = interface_key(name)
        mine = [i for i in self._interfaces(gid) if interface_key(str(i.get("name") or "")) == key]
        on_link = any(
            interface_key(str(port or "")) == key
            for edge in self._cut
            for end, port in (
                (edge.get("from"), edge.get("source_interface")),
                (edge.get("to"), edge.get("target_interface")),
            )
            if end == gid and port
        )
        config = self.collected.configs.get(gid)
        configured = bool(config and config.switching and key in config.switching.ports)
        if not name.strip() or (not mine and not on_link and not configured):
            raise PickError(f"{self.label(gid)} has no interface {name or '(none)'} on the map.")
        self._port_down(gid, name)

    def _port_down(self, gid: Any, name: str) -> None:
        key = interface_key(name)
        self.lost_ports.setdefault(gid, set()).add(key)
        self._dead_sets = None
        mine = [i for i in self._interfaces(gid) if interface_key(str(i.get("name") or "")) == key]
        if not any(i.get("ip") or i.get("cidr") for i in mine):
            # A port with no address of its own: a member of a port channel
            # or a switch port (``_settle``).
            self._loose.append((gid, name))

    def _links_on(self, gid: Any, key: str) -> list[tuple[dict, Any, str]]:
        """``(link, the device at its far end, the port there)`` of the map's
        links on a port of ``gid``."""
        found = []
        for edges in self.between.values():
            for edge in edges:
                a, b = edge.get("from"), edge.get("to")
                for end, port, other, far in (
                    (a, edge.get("source_interface"), b, edge.get("target_interface")),
                    (b, edge.get("target_interface"), a, edge.get("source_interface")),
                ):
                    if end == gid and port and interface_key(str(port)) == key:
                        found.append((edge, other, str(far or "")))
        return found

    def _take_down(self, edge: dict) -> None:
        """A link that goes down with what was failed (a member of a port
        channel that is shut)."""
        if self._down(edge):
            return
        self._extra_down.add(id(edge))
        self._cut.append(edge)
        for end in (edge.get("from"), edge.get("to")):
            self.adjacency[end] = [entry for entry in self.adjacency.get(end, []) if entry[2] is not edge]

    def _port_up(self, gid: Any, key: str) -> bool | None:
        """Whether a port is up now, as collected; ``None``: not collected."""
        mine = [i for i in self._interfaces(gid) if interface_key(str(i.get("name") or "")) == key]
        if not mine:
            return None
        return any(i.get("enabled", True) for i in mine)

    def _settle(self) -> None:
        """What goes down with each port that has no address of its own."""
        while self._loose:
            gid, name = self._loose.pop()
            key = interface_key(name)
            if (gid, key) in self._settled:
                continue
            self._settled.add((gid, key))
            if gid in self.unsure:
                continue
            reason = self._settle_port(gid, name, key)
            if reason:
                self.unsure.setdefault(gid, reason)
        for (gid, key), told in self._kept.items():
            if key not in self.lost_ports.get(gid, set()):
                self._say(told)

    def _settle_port(self, gid: Any, name: str, key: str) -> str:
        """Apply the port channel rule, then the VLAN interfaces the port
        was the last carrier of. Returns why it is not known (``""``: it is)."""
        label = self.label(gid)
        if not self._modelled(gid):
            return (
                f"{label} loses port {name}, which has no address of its own: whether a VLAN interface "
                "or a port channel goes down with it is not collected"
            )
        config = self._config(gid)
        switching = config.switching if config else None
        channels, _when, why = self._state(gid, "port_channel", "port channel")
        found = takeover.channel_of(channels, name)
        lost = self.lost_ports.setdefault(gid, set())
        if found is None and channels is None:
            port = switching.ports.get(key) if switching else None
            if port is None or port.channel:
                return (
                    f"{label} loses port {name}, and whether a port channel goes down with it is not known: "
                    f"{why[0].lower()}{why[1:].rstrip('.')}"
                )
        if found is not None:
            channel, member = found
            channel_name = str(channel.get("name") or "the port channel")
            channel_key = interface_key(channel_name)
            members = [m for m in channel.get("members") or [] if isinstance(m, dict)]
            if any(m.get("bundled") is None for m in members):
                return (
                    f"{label} loses port {name} of {channel_name}, and which of its members carry it now is "
                    "not read on this platform"
                )
            if not member.get("bundled"):
                self._say(f"{label}: {name} does not carry {channel_name} now, so losing it changes nothing there.")
                return ""
            bundled = [m for m in members if m.get("bundled")]
            left = [m for m in bundled if interface_key(str(m.get("port") or "")) not in lost]
            if switching is None:
                return (
                    f"{label} loses port {name} of {channel_name}, and the minimum number of links of "
                    f"{channel_name} cannot be read: the configuration of {label} is not collected"
                )
            if channel_key in switching.peer_links:
                return (
                    f"{channel_name} is the peer link of the pair {label} is in: what such a pair shuts when it "
                    "loses a member is not worked out"
                )
            minimum = max(1, switching.min_links.get(channel_key, 1))
            if len(left) >= minimum:
                names = ", ".join(str(m.get("port")) for m in left)
                # Said once every port is settled: the far end may still shut the channel.
                self._kept[(gid, channel_key)] = (
                    f"{label}: {channel_name} keeps {len(left)} of {len(bundled)} links ({names})."
                )
                kept = {interface_key(str(m.get("port") or "")) for m in left}
                for _edge, other, _far in self._links_on(gid, key):
                    joining = self.between.get(frozenset((gid, other)), [])
                    alive = [
                        e
                        for e in joining
                        if not self._down(e)
                        and any(
                            end == gid and port and interface_key(str(port)) in kept
                            for end, port in (
                                (e.get("from"), e.get("source_interface")),
                                (e.get("to"), e.get("target_interface")),
                            )
                        )
                    ]
                    if not alive:
                        return (
                            f"{channel_name} of {label} keeps {names}, and the map holds no link on "
                            f"{'it' if len(left) == 1 else 'them'} to {self.label(other)}: where "
                            f"{'it leads' if len(left) == 1 else 'they lead'} is not collected"
                        )
                    same = min(str(e.get("id")) for e in joining)
                    for each in joining:
                        self.bundles[each.get("id")] = same
                return ""
            gone = (
                "no member is left"
                if not left
                else f"{len(left)} of the {minimum} links it needs {'is' if len(left) == 1 else 'are'} left"
            )
            self._kept.pop((gid, channel_key), None)
            self._say(f"{label}: {channel_name} goes down with {name}: {gone}.")
            for each in left:
                port_key = interface_key(str(each.get("port") or ""))
                lost.add(port_key)
                self._settled.add((gid, port_key))
                for edge, other, far in self._links_on(gid, port_key):
                    self._take_down(edge)
                    if far and other not in self.failed_nodes and self._real(other)[0] is not None:
                        if interface_key(far) not in self.lost_ports.get(other, set()):
                            self._port_down(other, far)
            self._port_down(gid, channel_name)
            return ""
        # A switch port: the VLAN interfaces it was the last port of go down.
        if switching is None or key not in switching.ports:
            return (
                f"{label} loses port {name}, which has no address of its own: which VLANs it carries is not read "
                "from its configuration. Back up its configuration"
            )
        for interface in self._interfaces(gid):
            vlan = takeover.vlan_of(interface.get("name"))
            if vlan is None or interface.get("of") or not interface.get("cidr"):
                continue
            mine = takeover.carries(switching, key, vlan)
            if mine is False:
                continue
            svi = str(interface.get("name"))
            if mine is None:
                return (
                    f"{label} loses port {name}, and whether it carries VLAN {vlan} is not read from its configuration"
                )
            # The other ports that carry the VLAN, each up, down or not known
            # (its state, or whether it carries the VLAN, is not collected).
            states = [
                self._port_up(gid, other) if takeover.carries(switching, other, vlan) else None
                for other, port in switching.ports.items()
                if other != key
                and other not in lost
                and not port.channel
                and takeover.vlan_of(port.name) is None
                and (takeover.carries(switching, other, vlan) or (port.switchport and port.mode == "trunk"))
            ]
            if any(states):
                continue
            if any(state is None for state in states):
                return (
                    f"{label} loses port {name} in VLAN {vlan}, and whether {svi} stays up is not known: the state "
                    "of its other ports in that VLAN is not collected"
                )
            self._say(f"{label}: {svi} goes down with {name}: no other port that carries VLAN {vlan} is up.")
            self._port_down(gid, svi)
        return ""

    def _lose(self, gid: Any, port: str, other: Any, direct: bool) -> None:
        """``gid`` loses its end of a link to ``other``: the port the link
        names, else the interface of a subnet only the two share."""
        if self._real(gid)[0] is None:
            return  # no routes to work out: the trace follows the links on the map
        named = port and any(
            interface_key(str(i.get("name") or "")) == interface_key(port) for i in self._interfaces(gid)
        )
        if named and direct:
            self._port_down(gid, port)
            return
        if not named and any(not self._down(edge) for edge in self.between.get(frozenset((gid, other)), [])):
            return  # another link still joins the two
        theirs = [a for a in (_address(text) for text in self._addresses(other)) if a is not None]
        for interface in self._interfaces(gid):
            subnet = net(interface.get("cidr"))
            name = str(interface.get("name") or "")
            if named and interface_key(name) != interface_key(port):
                continue
            if subnet is None or subnet.version != 4 or interface.get("of") or not any(a in subnet for a in theirs):
                continue
            holders = {
                owner
                for address, owners in self.ip_owner.items()
                if (parsed := _address(address)) is not None and parsed in subnet
                for owner in owners
            }
            if holders == {gid, other} and subnet.prefixlen >= 30 and interface.get("kind") not in ("vlan", "svi"):
                self._port_down(gid, name)
                return
            port, named = name, True
            break
        if named:
            where = f"{self.label(gid)} {port}"
            if self._choice(("port", gid, interface_key(port)), f"{where} goes down.", f"{where} stays up."):
                self._port_down(gid, port)
            return
        self.unsure.setdefault(
            gid,
            f"the link between {self.label(gid)} and {self.label(other)} names no port of {self.label(gid)}, "
            f"so whether {self.label(gid)} sees it go is not known",
        )

    def _withdrawn(self, gid: Any, route: dict) -> bool:
        """Whether ``gid`` sees the way of ``route`` go: its interface is
        down, or its next hop is on connected networks that all are."""
        lost = self.lost_ports.get(gid)
        if not lost:
            return False

        def down(interface: dict) -> bool:
            return interface_key(str(interface.get("of") or interface.get("name") or "")) in lost

        name = str(route.get("interface") or "")
        if name:
            if interface_key(name) in lost:
                return True
            if any(down(i) for i in self._interfaces(gid) if i.get("name") == name):
                return True
        hop = _address(route.get("next_hop"))
        if hop is None:
            return False
        holders = [
            i
            for i in self._interfaces(gid)
            if (i.get("vrf") or "") == (route.get("vrf") or "")
            and (subnet := net(i.get("cidr"))) is not None
            and subnet.version == 4
            and hop in subnet
        ]
        return bool(holders) and all(down(i) for i in holders)

    def _cut_direct(self, gid: Any, other: Any) -> bool:
        """Every link of the map between the two is down, by the simulation."""
        edges = self.between.get(frozenset((gid, other)), [])
        return (
            bool(edges)
            and all(self._down(e) for e in edges)
            and any(e.get(_SIMULATED) or id(e) in self._extra_down for e in edges)
        )

    def _cut_off(self, gid: Any, other: Any) -> bool:
        """The two no longer reach each other: their links are down and no
        chain of links that carries a VLAN they share is shown or possible."""
        if not self._cut_direct(gid, other):
            return False
        joined = self._joined(gid, other)
        return joined is None or joined[0] == "down"

    def _dead(self, gid: Any, route: dict) -> bool:
        """Whether the next hop of ``route`` no longer answers: every device
        that holds it is failed, or cut off from ``gid`` by a failed link.
        An address several devices share answers where ``_gateway`` puts it."""
        address = str(route.get("next_hop") or "")
        if len(self.ip_owner.get(address, [])) > 1:
            kind, holder, _text = self._gateway(address)
            if kind == "unknown":
                return False  # followed, and ended as unknown where it is sent
            if kind == "none":
                return True
            if kind == "node":
                return holder != gid and self._cut_off(gid, holder)
        if address in self._failed_addresses()[0]:
            return True
        owners = [g for g in self.ip_owner.get(address, []) if g != gid]
        return bool(owners) and all(g in self.failed_nodes or self._cut_off(gid, g) for g in owners)

    def _lost_names(self, gid: Any) -> str:
        keys = self.lost_ports.get(gid) or set()
        names = sorted(str(i.get("name")) for i in self._interfaces(gid) if interface_key(str(i.get("name"))) in keys)
        return ", ".join(names) or "a link"

    # ── Layer 2: a VLAN over the links that are left ───────────────────────
    def _l2(self) -> dict[Any, list[dict]]:
        if self._layer2 is None:
            found: dict[Any, list[dict]] = {}
            for edges in self.between.values():
                for edge in edges:
                    if str(edge.get("protocol") or "").lower().startswith(("vpn", "autovpn")):
                        continue
                    found.setdefault(edge.get("from"), []).append(edge)
                    found.setdefault(edge.get("to"), []).append(edge)
            self._layer2 = found
        return self._layer2

    def _end_carries(self, gid: Any, port: str, vlan: int, after: bool) -> tuple[bool | None, str, dict | None]:
        """``(whether the port carries the VLAN, why that is not known, its
        spanning tree entry)``. After the failure a port also has to be one
        spanning tree can bring into use: it is up in the VLAN now and in no
        state spanning tree does not recover from."""
        label = self.label(gid)
        if not port:
            return None, f"the link names no port of {label}", None
        if any(
            (i.get("ip") or i.get("cidr")) and interface_key(str(i.get("name") or "")) == interface_key(port)
            for i in self._interfaces(gid)
        ):
            return False, "", None  # a routed port
        config = self._config(gid) if self._modelled(gid) else None
        switching = config.switching if config else None
        if switching is None:
            return None, f"the switch ports of {label} are not read from a configuration backup", None
        told = takeover.carries(switching, port, vlan)
        if told is None:
            return None, f"whether {label} {port} carries VLAN {vlan} is not read from its configuration", None
        if not told or not after:
            return told, "", None
        if takeover.filters_bpdus(switching, port):
            return None, f"{label} {port} filters spanning tree messages", None
        data, _when, why = self._state(gid, "spanning_tree", "spanning tree")
        if data is None:
            return None, f"{why[0].lower()}{why[1:].rstrip('.')}", None
        own = switching.ports.get(interface_key(port))
        name = own.channel if own is not None and own.channel else port
        reason, entry = takeover.stp_port(data, vlan, name)
        if reason:
            return None, f"{label}: {reason}", None
        if entry is None or takeover.stp_stuck(data, vlan, name, entry):
            return False, "", None  # not a port spanning tree can open
        return True, "", entry

    def _reach(self, start: Any, vlan: int, after: bool) -> tuple[dict[Any, list[dict]], dict[Any, str]]:
        """The devices ``start`` reaches in ``vlan`` over links whose both
        ports carry it: ``(device -> the links of one chain to it, device ->
        why a chain to it is not shown)``. ``after``: with the failure
        applied, over switches whose spanning tree is collected. A port
        spanning tree blocks now counts: it is the backup."""
        key = (start, vlan, after)
        if key in self._reached:
            return self._reached[key]
        sure: dict[Any, list[dict]] = {start: []}
        maybe: dict[Any, str] = {}

        def usable(edge: dict, other: Any) -> bool:
            if not after:
                return not (edge.get(_WAS_DOWN) if edge.get(_SIMULATED) else Tracer._down(edge))
            if self._down(edge) or other in self.failed_nodes:
                return False
            return not any(
                port and interface_key(str(port)) in self.lost_ports.get(end, set())
                for end, port in (
                    (edge.get("from"), edge.get("source_interface")),
                    (edge.get("to"), edge.get("target_interface")),
                )
            )

        def ends(edge: dict, node: Any) -> tuple[Any, str, str]:
            a, b = edge.get("from"), edge.get("to")
            near, far = str(edge.get("source_interface") or ""), str(edge.get("target_interface") or "")
            return (b, near, far) if a == node else (a, far, near)

        queue = [start]
        while queue:
            node = queue.pop(0)
            for edge in self._l2().get(node, []):
                other, near, far = ends(edge, node)
                if other in sure or not usable(edge, other):
                    continue
                mine = self._end_carries(node, near, vlan, after)
                theirs = self._end_carries(other, far, vlan, after)
                if mine[0] is False or theirs[0] is False:
                    continue
                if mine[0] is None or theirs[0] is None:
                    maybe.setdefault(other, mine[1] or theirs[1])
                    continue
                step = {"from": node, "to": other, "near": near, "far": far, "stp": (mine[2], theirs[2])}  # one link
                sure[other] = [*sure[node], step]
                queue.append(other)
        for node in sure:
            maybe.pop(node, None)
        if after:
            # Past a link that is not decided, nothing is: every device a
            # chain may still lead to is undecided for the same reason.
            queue = list(maybe)
            while queue:
                node = queue.pop(0)
                for edge in self._l2().get(node, []):
                    other, near, far = ends(edge, node)
                    if other in sure or other in maybe or not usable(edge, other):
                        continue
                    if False in (
                        self._end_carries(node, near, vlan, True)[0],
                        self._end_carries(other, far, vlan, True)[0],
                    ):
                        continue
                    maybe[other] = maybe[node]
                    queue.append(other)
        self._reached[key] = (sure, maybe)
        return sure, maybe

    def _step_text(self, step: dict) -> tuple[str, bool]:
        """One link of a chain, and whether spanning tree blocks it now."""
        text = f"{self.label(step['from'])} {step['near']} to {self.label(step['to'])} {step['far']}"
        for entry in step["stp"]:
            role, state = str((entry or {}).get("role") or ""), str((entry or {}).get("state") or "")
            if state in ("blocking", "discarding") or role in ("alternate", "backup"):
                return f"{text}, blocked now ({role or state}); spanning tree opens it", True
        return text, False

    def _and(self, nodes: Iterable[Any]) -> str:
        names = sorted(self.label(node) for node in nodes)
        return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"

    def _segment(self, gid: Any, vlan: int, address: str) -> tuple[str, str]:
        """Whether what is attached in ``vlan`` still reaches ``gid``, its
        gateway there, after the failure: ``("", "")`` when the failure is
        not in the VLAN, ``("ok", the chain)``, ``("unknown", why)`` or
        ``("lost", why)``. Where ``address`` is attached is not collected, so
        every switch that carried the VLAN to ``gid`` has to reach it still."""
        key = (gid, vlan)
        if key in self._segments:
            return self._segments[key]
        before, leaves = self._reach(gid, vlan, False)
        members = [node for node in (*before, *leaves) if node != gid]
        inside = {gid, *members}
        hit = any(node in self.failed_nodes for node in members) or any(
            edge.get("from") in inside and edge.get("to") in inside for edge in self._cut
        )
        left = [node for node in members if node not in self.failed_nodes]
        found = ("", "")
        if hit and left:
            label = self.label(gid)
            sure, maybe = self._reach(gid, vlan, True)
            unknown = [node for node in left if node not in sure and node in maybe]
            gone = [node for node in left if node not in sure and node not in maybe]
            if unknown:
                found = (
                    "unknown",
                    f"VLAN {vlan}: whether {self._and(unknown)} still "
                    f"{'reaches' if len(unknown) == 1 else 'reach'} {label} at layer 2 cannot be shown: "
                    f"{maybe[unknown[0]]}.",
                )
            elif gone and len(gone) == len(left):
                found = ("lost", f"No link that carries VLAN {vlan} joins {self._and(gone)} to {label}.")
            elif gone:
                found = (
                    "unknown",
                    f"VLAN {vlan}: {self._and(gone)} no longer "
                    f"{'reaches' if len(gone) == 1 else 'reach'} {label}, and whether {address} is attached "
                    "there is not collected.",
                )
            else:
                opened = list(
                    dict.fromkeys(
                        told for node in left for told, blocked in map(self._step_text, sure[node]) if blocked
                    )
                )
                if opened:
                    text = f"VLAN {vlan}: {'; '.join(opened)}. {_NOT_PREDICTED}"
                else:
                    text = (
                        f"VLAN {vlan}: {self._and(left)} still {'reaches' if len(left) == 1 else 'reach'} "
                        f"{label} over links that are up now."
                    )
                fallen = [node for node in members if node in self.failed_nodes]
                if fallen:
                    text += f" What is attached to {self._and(fallen)} alone is down with it."
                found = ("ok", text)
        self._segments[key] = found
        return found

    def _joined(self, a: Any, b: Any) -> tuple[str, str] | None:
        """Whether ``a`` still reaches ``b`` at layer 2 in a VLAN both have
        an interface in: ``("up", the chain)``, ``("unknown", why)`` or
        ``("down", why)``; ``None`` when they share no VLAN."""
        key = (a, b)
        if key in self._joins:
            return self._joins[key]

        def vlans(gid: Any) -> dict[int, str]:
            return {
                vlan: str(i.get("cidr"))
                for i in self._interfaces(gid)
                if i.get("cidr")
                and not i.get("of")
                and (vlan := takeover.vlan_of(i.get("name"))) is not None
                and interface_key(str(i.get("name"))) not in self.lost_ports.get(gid, set())
            }

        found: tuple[str, str] | None = None
        if b not in self.failed_nodes and a not in self.failed_nodes:
            mine, theirs = vlans(a), vlans(b)
            for vlan in sorted(v for v in mine if theirs.get(v) == mine[v]):
                sure, maybe = self._reach(a, vlan, True)
                if b in sure:
                    chain = ", then ".join(self._step_text(step)[0] for step in sure[b])
                    found = ("up", f"VLAN {vlan}: {chain}. {_NOT_PREDICTED}")
                    break
                if b in maybe:
                    found = (
                        "unknown",
                        f"VLAN {vlan}: whether {self.label(a)} still reaches {self.label(b)} at layer 2 cannot "
                        f"be shown: {maybe[b]}.",
                    )
                elif found is None:
                    found = ("down", f"No link that carries VLAN {vlan} joins {self.label(a)} to {self.label(b)}.")
        self._joins[key] = found
        return found

    # ── Who answers on a shared address ────────────────────────────────────
    def _gateway(self, address: str) -> tuple[str, Any, str]:
        """Which of the devices that share ``address`` answers on it after
        the failure: ``("keep", None, "")`` when none of them is touched,
        ``("node", device, what the rule did)``, ``("unknown", None, why)``
        or ``("none", None, why)`` when no healthy member is left."""
        if address not in self._gateways:
            self._gateways[address] = ("unknown", None, f"Who answers on {address} depends on itself.")
            self._gateways[address] = self._gateway_after(address)
        return self._gateways[address]

    def _holds_on(self, gid: Any, address: str) -> str:
        """The key of the interface ``gid`` holds ``address`` on."""
        for interface in self._interfaces(gid):
            if interface.get("ip") == address:
                return interface_key(str(interface.get("of") or interface.get("name") or ""))
        return ""

    def _gateway_after(self, address: str) -> tuple[str, Any, str]:
        owners = list(self.ip_owner.get(address, []))
        if len(owners) < 2:
            return "keep", None, ""
        gone = [
            m
            for m in owners
            if m in self.failed_nodes or ((key := self._holds_on(m, address)) and key in self.lost_ports.get(m, set()))
        ]
        partly = [m for m in owners if m not in gone and self.lost_ports.get(m)]
        if not gone and not partly:
            return "keep", None, ""
        alive = [m for m in owners if m not in gone]
        groups: dict[Any, dict | None] = {}
        reasons: list[str] = []
        for member in owners:
            data, _when, why = self._state(member, "gateway", "gateway group")
            groups[member] = takeover.group_of(data, address)
            if data is None:
                reasons.append(why)
        if not any(groups.values()):
            return self._pair(address, owners, gone, partly, alive, reasons)
        told = next(group for group in groups.values() if group)
        name = f"{str(told.get('protocol') or 'gateway').upper()} group {told.get('group')}".strip()
        if not alive:
            return "none", None, f"Every device that holds {address} ({name}) is down."
        lacking = [m for m in alive if not groups[m]]
        if lacking:
            return (
                "unknown",
                None,
                f"{self._and(lacking)} would answer on {address} ({name}), and the state of that group there is "
                f"not collected. {_COLLECT}",
            )

        def state(member: Any) -> str:
            return str((groups[member] or {}).get("state") or "").lower()

        healthy = [m for m in alive if state(m) in takeover.HEALTHY_STATES]
        unfit = [
            f"{self.label(m)} is in state {state(m).capitalize() or 'unknown'} now and does not count as a backup"
            for m in alive
            if m not in healthy
        ]
        active = sorted((m for m in healthy if state(m) in takeover.ACTIVE_STATES), key=self.label)
        if gone:
            if not healthy:
                return "none", None, f"No gateway is left for {address} ({name}): {'; '.join(unfit)}."
            if active:
                # The member that holds the address now stays: no path changes by this rule.
                second = [m for m in healthy if m != active[0]]
                stays = f"Gateway {address} stays on {self.label(active[0])} ({name})." + (
                    "" if second else f" No second gateway is left for {address}."
                )
                self._say(stays)
                self._stays[address] = stays
                return "node", active[0], ""
            if len(healthy) == 1:
                only = "the only member left" if len(alive) == 1 else "the only healthy member left"
                return "node", healthy[0], f"Gateway {address} moves to {self.label(healthy[0])} ({name}, {only})."
            return self._highest(address, name, healthy, groups)
        if len(active) != 1:
            return (
                "unknown",
                None,
                f"Which device answers on {address} ({name}) now is not shown by the collected group state, so "
                f"what the loss of {self._lost_names(partly[0])} on {self.label(partly[0])} changes is not known.",
            )
        holder = active[0]
        others = [m for m in healthy if m != holder]
        group = groups[holder] or {}
        if holder not in partly or not others or group.get("tracking") == []:
            return "node", holder, ""
        moves = self._tracking(holder, group, [groups[m] or {} for m in others])
        if moves is False:
            return "node", holder, ""
        kind, other, text = (
            ("node", others[0], "") if len(others) == 1 else self._highest(address, name, others, groups)
        )
        if kind != "node":
            return kind, other, text
        lost = self._lost_names(holder)
        if moves is None:
            moves = self._choice(
                ("gateway", address),
                f"{address} moves to {self.label(other)}.",
                f"{address} stays on {self.label(holder)}.",
            )
        if moves:
            return (
                "node",
                other,
                f"Gateway {address} moves to {self.label(other)} ({name}): {self.label(holder)} gives it up "
                f"after losing {lost}.",
            )
        return "node", holder, f"Gateway {address} stays on {self.label(holder)} ({name}) after it loses {lost}."

    def _highest(
        self, address: str, name: str, members: list[Any], groups: dict[Any, dict | None]
    ) -> tuple[str, Any, str]:
        """Of several members that can take the address, the one with the
        highest collected priority; each is followed when that is not collected."""
        priorities = {m: (groups[m] or {}).get("priority") for m in members}
        if all(isinstance(value, int) for value in priorities.values()):
            top = max(priorities.values())  # type: ignore[type-var]
            first = [m for m in members if priorities[m] == top]
            if len(first) == 1:
                return (
                    "node",
                    first[0],
                    f"Gateway {address} moves to {self.label(first[0])} ({name}, priority {top}, the highest of "
                    "those left).",
                )
        ordered = sorted(members, key=self.label)
        for member in ordered[:-1]:
            label = self.label(member)
            if self._choice(
                ("gateway", address, member), f"{address} moves to {label}.", f"{address} does not move to {label}."
            ):
                return "node", member, f"Gateway {address} moves to {label} ({name}); priorities are not collected."
        last = ordered[-1]
        return "node", last, f"Gateway {address} moves to {self.label(last)} ({name}); priorities are not collected."

    def _tracking(self, holder: Any, group: dict, others: list[dict]) -> bool | None:
        """Whether the member that holds a group's address gives it up for
        what it lost; ``None`` when priority, decrement and the other
        members' priority and preempt do not decide it."""
        tracking, priority = group.get("tracking"), group.get("priority")
        if tracking is None or not isinstance(priority, int):
            return None
        lost = self.lost_ports.get(holder, set())
        drop = 0
        for tracked in tracking:
            if tracked.get("kind") != "interface":
                return None  # an object: what it watches is not read
            if interface_key(str(tracked.get("name") or "")) in lost:
                if not isinstance(tracked.get("decrement"), int):
                    return None
                drop += tracked["decrement"]
        if not drop:
            return False
        if any(not isinstance(o.get("priority"), int) or o.get("preempt") is None for o in others):
            return None
        return any(o["preempt"] and o["priority"] > priority - drop for o in others)

    def _pair(
        self, address: str, owners: list[Any], gone: list[Any], partly: list[Any], alive: list[Any], reasons: list[str]
    ) -> tuple[str, Any, str]:
        """The firewall pair rule: the standby takes over the addresses and
        rules of the active unit when it is ready and in sync now and its
        own links are on the map."""
        data: dict | None = None
        when = ""
        for member in owners:
            found, read, _why = self._state(member, "pair", "firewall pair")
            if found and found.get("paired"):
                data, when = found, read
                break
        names = self._and(owners)
        if data is None:
            why = f" {reasons[0]}" if reasons else ""
            return (
                "unknown",
                None,
                f"{names} share {address}, and no gateway group or firewall pair state that says which of them "
                f"answers on it is collected.{why}",
            )
        if data.get("mode") != "active-passive":
            return (
                "unknown",
                None,
                f"{names} are a firewall pair whose units are both active: it is not worked out as one device.",
            )
        units = {m: takeover.unit_of(data, self.label(m)) for m in owners}
        primary = [m for m in owners if (units[m] or {}).get("role") == "primary"]
        if any(unit is None for unit in units.values()) or len(primary) != 1:
            return (
                "unknown",
                None,
                f"The units of the firewall pair that holds {address} could not be matched to {names} by name.",
            )
        active = primary[0]
        standby = [m for m in alive if m != active]
        if active not in gone:
            if active not in partly or not standby:
                if gone:
                    self._say(f"No second firewall is left for {self.label(active)}.")
                return "node", active, ""
            serial = str((units[active] or {}).get("serial") or "")
            monitored = {
                interface_key(str(row.get("interface") or ""))
                for row in data.get("monitored") or []
                if str(row.get("unit") or "") == serial
            }
            if monitored and not monitored & self.lost_ports.get(active, set()):
                return "node", active, ""
            lost = self._lost_names(active)
            if not self._choice(
                ("pair", address),
                f"The pair switches to {self.label(standby[0])}.",
                f"The pair stays on {self.label(active)}.",
            ):
                return "node", active, f"{self.label(active)} stays the active firewall after it loses {lost}."
        if not standby:
            return "none", None, f"No unit of the firewall pair that holds {address} is left."
        other = standby[0]
        label, unit = self.label(other), units[other] or {}
        ready, synced = data.get("standby_ready"), data.get("in_sync")
        if unit.get("in_sync") is False:
            synced = False
        if ready is False:
            health = str(data.get("health") or "not healthy")
            return (
                "none",
                None,
                f"{label} is not ready to take over now (the pair reports {health}) and does not count as a backup.",
            )
        if ready is None or synced is None:
            return (
                "unknown",
                None,
                f"{label} would take over {address}, and whether it is ready and in sync is not collected. {_COLLECT}",
            )
        if synced is False:
            return (
                "unknown",
                None,
                f"{label} would take over {address}, but its configuration is not in sync with "
                f"{self.label(active)}: which rules it applies is not known.",
            )
        if not self.linked.get(other) or self._real(other)[0] is None:
            return (
                "unknown",
                None,
                f"{label} would take over, but its own connections are not collected: add {label} to the "
                "inventory and collect its neighbors.",
            )
        return (
            "node",
            other,
            f"{label} takes over {address} and the rules of {self.label(active)}; {label} reported in sync"
            f"{f' on {when}' if when else ''}.",
        )

    def _lone_pair(self, gid: Any) -> str:
        """Why the loss of ``gid`` is not decided when it is a firewall pair
        the map shows as one device (``""``: it is not one)."""
        if not self._modelled(gid):
            return ""
        if not self.collected.has(gid):
            self.collected.wanted.add(gid)
            return ""
        row = self.collected.routing.get(gid, {}).get("pair") or {}
        data = row.get("data") or {}
        if row.get("status") != "ok" or not data.get("paired"):
            return ""
        label = self.label(gid)
        mine = takeover.unit_of(data, label)
        other = next(
            (str(u.get("name")) for u in data.get("units") or [] if u is not mine and u.get("role") == "secondary"),
            "the other unit",
        )
        return (
            f"{label} is a firewall pair that the map shows as one device. {other[0].upper()}{other[1:]} would "
            f"take over, but its own connections are not collected: add {other} to the inventory and collect its "
            "neighbors."
        )

    # ── What is collected ──────────────────────────────────────────────────
    def _config(self, gid: Any) -> HostConfig | None:
        if not self.collected.has(gid):
            self.collected.wanted.add(gid)
            return None
        config = self.collected.configs.get(gid)
        if config and config.captured_at:
            self.dates.add(config.captured_at)
        return config

    def _state(self, gid: Any, kind: str, name: str) -> tuple[dict | None, str, str]:
        """``(data, when it was read, why there is none)`` of a host's
        routing state of ``kind``."""
        label = self.label(gid)
        if not self._modelled(gid):
            return None, "", f"The {name} data of {label} is not collected: it is not a device read over SSH."
        if not self.collected.has(gid):
            self.collected.wanted.add(gid)
            return None, "", f"The {name} data of {label} was not read for this simulation."
        row = self.collected.routing.get(gid, {}).get(kind)
        if row is None:
            return None, "", f"The {name} data of {label} is not collected. {_COLLECT}"
        if row.get("status") != "ok":
            return None, "", f"The {name} data of {label} could not be read: {row.get('reason') or 'unknown'}."
        if row.get("truncated"):
            return None, "", f"The {name} data of {label} was cut off at the storage limit."
        when = str(row.get("captured_at") or "")
        if when:
            self.dates.add(when)
        return row.get("data") or {}, when, ""

    # ── One device, one destination ────────────────────────────────────────
    def decide(self, gid: Any, dst: Network, vrf: str = "") -> _Decision:
        key = (gid, vrf, dst)
        if key in self._decisions:
            return self._decisions[key]
        routes = [r for r in (self._real(gid)[0] or {}).get("routes") or [] if isinstance(r, dict)]
        if key in self._deciding:
            return _Decision(routes, unknown=f"The route of {self.label(gid)} to {dst} depends on itself.")
        self._deciding.add(key)
        try:
            found = self._decide(gid, routes, dst, vrf)
        finally:
            self._deciding.discard(key)
        self._decisions[key] = found
        return found

    def _decide(self, gid: Any, routes: list[dict], dst: Network, vrf: str) -> _Decision:
        found = _Decision(routes)
        label = self.label(gid)
        if not self._modelled(gid):
            # Its routes stand; a path that ends beyond it is unknown (``_direction``).
            best, _narrower = longest_route(routes, dst, vrf)
            members = equal_routes(routes, best, vrf) if best is not None else []
            if any(self._withdrawn(gid, r) or self._dead(gid, r) for r in members):
                found.unknown = (
                    f"What {label} does when it loses the way its route to {best['prefix']} takes is not worked "  # type: ignore[index]
                    "out: its routes are not read from a route table over SSH."
                )
            return found
        table = list(routes)
        if self.captures is not None:
            if gid not in self.captures:
                return _Decision(routes, unknown=f"No route table was collected for {label}. {_COLLECT}")
            if self.captures[gid]:
                self.dates.add(str(self.captures[gid]))
        missing = (self._real(gid)[0] or {}).get("not_collected") or []
        if any(reason in missing for reason in (EMPTY_CAPTURE, NOT_RECOGNISED, TRUNCATED)):
            return _Decision(routes, unknown=f"The route table of {label} is incomplete. {_COLLECT}")
        for _pass in range(8):
            best, _narrower = longest_route(table, dst, vrf)
            if best is None:
                break
            members = equal_routes(table, best, vrf)
            if gid in self.unsure and any(self._dead(gid, m) and not self._withdrawn(gid, m) for m in members):
                reason = self.unsure[gid]
                found.unknown = f"{reason[0].upper()}{reason[1:]}."
                break
            protocol = _protocol(best)
            if protocol == "static":
                table, again = self._static(gid, table, members, found, vrf)
            elif protocol == "ospf":
                table, again = self._ospf(gid, table, members, found, vrf)
            elif protocol == "bgp":
                table, again = self._bgp(gid, table, members, found, vrf)
            elif protocol == "other":
                table, again = self._learned(gid, table, members, found, "")
            elif self._withdrawn(gid, best):
                table = [r for r in table if r is not best]
                found.changed = True
                where = f" on {best['interface']}" if best.get("interface") else ""
                found.notes.append(f"{label} loses {best.get('prefix')}{where}, which is down.")
                table, again = self._after_loss(
                    gid, table, str(best["prefix"]), vrf, found, "connected", _distance(best)
                )
            else:
                again = False
            if not again or found.unknown:
                break
        else:
            found.unknown = f"The routes of {label} to {dst} did not settle."
        found.routes = table
        return found

    def _tracked_down(self, gid: Any, static: StaticRoute) -> bool:
        if not static.tracked:
            return False
        key = ("track", gid, static.vrf, static.prefix, static.next_hop, static.interface)
        route = f"{self.label(gid)}'s tracked route to {static.prefix} via {static.next_hop or static.interface}"
        return self._choice(key, f"{route} is withdrawn.", f"{route} stays up.")

    def _static(
        self, gid: Any, table: list[dict], members: list[dict], found: _Decision, vrf: str
    ) -> tuple[list[dict], bool]:
        label, prefix = self.label(gid), str(members[0].get("prefix"))
        config = self._config(gid)
        distance = self._static_baseline(gid, config, members, prefix, vrf) if config else _distance(members[0])
        if distance is None:
            found.unknown = (
                f"The collected configuration does not explain the static routes {label} uses now for {prefix}. "
                "Back up its configuration and collect its route table again."
            )
            return table, False
        live = []
        for member in members:
            if self._withdrawn(gid, member):
                continue
            static = config.static_of(member) if config else None
            if static and self._tracked_down(gid, static):
                continue
            live.append(member)
        if not live:
            found.changed = True
            why = f"{self._lost_names(gid)} is down" if all(self._withdrawn(gid, m) for m in members) else "tracking"
            found.notes.append(
                f"{label} withdraws its static route to {prefix} ({', '.join(_way(m) for m in members)}): {why}."
            )
            table = [r for r in table if all(r is not m for m in members)]
            return self._after_loss(gid, table, prefix, vrf, found, "static", distance)
        if len(live) < len(members):
            table = [r for r in table if all(r is not m for m in members) or any(r is m for m in live)]
            found.changed = True
            found.notes.append(
                f"{label}: {len(live)} of {len(members)} equal-cost paths to {prefix} "
                f"{'remains' if len(live) == 1 else 'remain'}."
            )
        for member in live:
            hop = member.get("next_hop")
            static = config.static_of(member) if config is not None else None
            if config is None or not config.tracking_read or static is None:
                found.stale = (
                    f"Whether {label} tracks its static route to {prefix} {_way(member)} is not known. "
                    "A failure farther along the path could cause it to use a backup route."
                )
                continue
            if not self._dead(gid, member):
                continue
            others = [s for s in config.statics if net(s.prefix) == net(prefix) and s is not static]
            spare = min((s.distance or 1 for s in others), default=None)
            text = (
                f"{label} shares {prefix} with {hop}, which no longer answers: the connections it sends that way "
                "are lost."
                if len(live) > 1
                else f"{label} keeps its route to {hop}, which no longer answers."
            )
            if len(live) == 1 and spare is not None and not static.tracked:
                text += (
                    f" A route with distance {spare} is configured but is not taken: nothing tells {label} the "
                    "next hop is gone."
                )
            found.notes.append(text)
        return table, False

    def _may_hold(self, gid: Any, protocol: str, prefix: str) -> bool:
        """Whether ``protocol`` on ``gid`` may hold a route to ``prefix``
        that is not in the route table now."""
        if protocol == "OSPF":
            data, _when, _why = self._state(gid, "ospf", "OSPF")
            if data is None:
                return True
            for process in data.get("processes") or []:
                if any(e.get("prefix") == prefix for e in process.get("externals") or []):
                    return True
                for sections in (process.get("areas") or {}).values():
                    for kind, entries in sections.items():
                        for entry in entries:
                            if entry.get("prefix") == prefix:
                                return True
                            if kind == "routers" and any(_stub(x) == prefix for x in entry.get("links") or []):
                                return True
            return False
        if protocol == "BGP":
            data, _when, _why = self._state(gid, "bgp", "BGP")
            if data is None:
                return True
            if not data.get("running"):
                return False
            table = data.get("table") or {}
            network = net(prefix)
            if not table.get("read") or (network is not None and network.prefixlen and network.is_global):
                return True  # a public prefix is kept only when it overlaps a collected subnet
            return any(p.get("prefix") == prefix for p in table.get("paths") or [])
        return True

    def _configured_statics(
        self, gid: Any, config: HostConfig, prefix: str, vrf: str
    ) -> Iterable[tuple[StaticRoute, dict]]:
        """Eligible before applying the failure; use the same inputs for both selections."""
        for static in config.statics:
            if net(static.prefix) != net(prefix) or vrf_name(static.vrf) != vrf:
                continue
            entry = route_entry(
                prefix,
                "static",
                next_hop=static.next_hop,
                iface=static.interface,
                vrf=vrf,
                metric=static.distance,
                distance=static.distance or 1,
                source="Static route, read from the configuration",
                priority=static.priority,
            )
            if entry["interface"]:
                named = next(
                    (
                        i
                        for i in self._interfaces(gid)
                        if interface_key(str(i.get("name"))) == interface_key(entry["interface"])
                    ),
                    None,
                )
                entry["interface"] = str(named["name"]) if named else entry["interface"]
                if named is not None and not named.get("enabled", True):
                    continue
            if static.distance == 255:
                continue
            hop = _address(entry["next_hop"])
            holders = [
                i
                for i in self._interfaces(gid)
                if hop is not None
                and (i.get("vrf") or "") == vrf
                and (subnet := net(i.get("cidr"))) is not None
                and subnet.version == 4
                and hop in subnet
            ]
            if holders and not any(i.get("enabled", True) for i in holders):
                continue  # not in use now because its own interface is shut down
            yield static, entry

    def _static_baseline(self, gid: Any, config: HostConfig, members: list[dict], prefix: str, vrf: str) -> int | None:
        """The installed distance, even if omitted from the capture, or None on a mismatch."""
        configured = list(self._configured_statics(gid, config, prefix, vrf))
        if not configured:
            return None
        rank = min((_distance(r), r.get("priority") or 0) for _, r in configured)
        winners = [s for s, r in configured if (_distance(r), r.get("priority") or 0) == rank]
        selected = HostConfig(statics=winners)
        installed = [selected.static_of(member) for member in members]
        if (
            None not in installed
            and all(s in installed for s in winners)
            and len(installed) == len(winners)
            and all(m.get("distance") in (None, rank[0]) for m in members)
            and all(m.get("priority") in (None, rank[1]) for m in members)
        ):
            return rank[0]
        return None

    def _after_loss(
        self, gid: Any, table: list[dict], prefix: str, vrf: str, found: _Decision, held: str, installed_distance: int
    ) -> tuple[list[dict], bool]:
        """Compare all same-prefix candidates before trying a less specific route."""
        label = self.label(gid)
        config = self._config(gid)
        if config is None:
            found.unknown = (
                f"The configuration of {label} is not collected, so a backup route to {prefix} that is not in "
                "its route table now cannot be read. Back up its configuration."
            )
            return table, False
        left = [
            r
            for r in table
            if r.get("enabled", True) and net(r.get("prefix")) == net(prefix) and (r.get("vrf") or "") == vrf
        ]
        candidates = []
        for static, entry in self._configured_statics(gid, config, prefix, vrf):
            if held != "static" and _distance(entry) <= installed_distance:
                found.unknown = f"The configured static route to {prefix} does not explain the route {label} uses now."
                return table, False
            if not self._withdrawn(gid, entry) and not self._tracked_down(gid, static):
                candidates.append(entry)
        first = min(((_distance(c), c.get("priority") or 0) for c in candidates), default=None)
        learned: list[_Decision] = []
        for name in config.routing:
            if name.upper() == held.upper() or any(_protocol(r) == name.lower() for r in left):
                continue
            if not self._may_hold(gid, name, prefix):
                continue
            backup = _Decision([])
            if vrf or name not in ("OSPF", "BGP") or config.distance_changed or self.poison:
                found.unknown = (
                    f"{label} also runs {name}, which may hold another route to {prefix} that is not in its route "
                    "table now. Its preference cannot be decided from the collected routes."
                )
                return table, False
            if name == "OSPF":
                self._ospf_backup(gid, prefix, backup, installed_distance)
            else:
                self._bgp_backup(gid, prefix, backup, installed_distance)
            if backup.unknown:
                found.unknown = backup.unknown
                return table, False
            if backup.routes:
                learned.append(backup)
        floor = min((_distance(r) for r in left), default=None)
        if learned:
            distance = min(_distance(d.routes[0]) for d in learned)
            if (floor is None or distance <= floor) and (first is None or distance <= first[0]):
                preferred = [d for d in learned if _distance(d.routes[0]) == distance]
                if len(preferred) > 1 or distance == floor or (first and distance == first[0]):
                    found.unknown = f"{label} has competing protocols at the same distance for {prefix}."
                    return table, False
                found.notes.extend(preferred[0].notes)
                return [r for r in table if r not in left] + preferred[0].routes, False
        if first is not None:
            winners = [c for c in candidates if (_distance(c), c.get("priority") or 0) == first]
            if first[0] == floor:
                found.unknown = f"{label} has static and learned routes at the same distance for {prefix}."
                return table, False
            if floor is None or first[0] < floor:
                for winner in winners:
                    hop = _address(winner.get("next_hop"))
                    connected = hop is None or any(
                        (i.get("vrf") or "") == vrf
                        and i.get("enabled", True)
                        and (subnet := net(i.get("cidr"))) is not None
                        and subnet.version == 4
                        and hop in subnet
                        for i in self._interfaces(gid)
                    )
                    if not connected:
                        found.unknown = (
                            f"{label} has a static route to {prefix} via {hop} in its configuration, and that next "
                            "hop is on no connected network: whether the route comes into use is not worked out."
                        )
                        return table, False
                    winner["source"] = f"Static route, distance {first[0]}, read from the configuration"
                    found.notes.append(
                        f"{label}: static route {prefix} {_way(winner)}, distance {first[0]}, read from the "
                        "configuration; not in use now."
                    )
                found.changed = True
                # The ordinary tracer ranks a dynamic default above a
                # static default. Only install the administrative winner.
                return [r for r in table if r not in left] + winners, False
        # A replacement already selected by the dynamic protocol has
        # already passed its baseline check. Otherwise try the wider prefix.
        return table, held == "static" or not left

    def _learned(
        self, gid: Any, table: list[dict], members: list[dict], found: _Decision, why: str
    ) -> tuple[list[dict], bool]:
        """A route learned by a protocol whose other paths are not worked
        out (``why``: the reason, for OSPF and BGP): it stands while the
        device sees nothing of it go and the path over it is whole."""
        label, prefix = self.label(gid), str(members[0].get("prefix"))
        source = str(members[0].get("source") or "a routing protocol")
        live = [m for m in members if not self._withdrawn(gid, m)]
        reason = why or f"{source} is not worked out by the simulation."
        if len(live) != len(members):
            found.unknown = (
                f"{label} learned its route to {prefix} by {source} and loses it with {self._lost_names(gid)}. "
                f"What replaces it is not known: {reason}"
            )
            return table, False
        if why:
            found.unknown = reason
        else:
            found.stale = (
                f"{label} learned its route to {prefix} by {source}, and its other paths are not known: {reason}"
            )
        return table, False

    # ── OSPF ───────────────────────────────────────────────────────────────
    def _failed_addresses(self) -> tuple[set[str], set[str], list[tuple[set[str], set[str]]]]:
        """``(the addresses of interfaces that are down, those of failed
        devices, per device that lost an interface its addresses and the
        networks of the interfaces it lost)``."""
        if self._dead_sets is None:
            fallen: set[str] = set()
            for node in self.failed_nodes:
                fallen |= self._addresses(node)
            dead = set(fallen)
            stubs: list[tuple[set[str], set[str]]] = []
            for gid, keys in self.lost_ports.items():
                networks: set[str] = set()
                for interface in self._interfaces(gid):
                    if interface_key(str(interface.get("of") or interface.get("name") or "")) not in keys:
                        continue
                    if interface.get("ip"):
                        dead.add(str(interface["ip"]))
                    if interface.get("cidr"):
                        networks.add(str(interface["cidr"]))
                stubs.append(({str(i.get("ip")) for i in self._interfaces(gid) if i.get("ip")}, networks))
            self._dead_sets = (dead, fallen, stubs)
        return self._dead_sets

    def _ospf_paths(
        self, gid: Any, data: dict, prefix: str, failed: bool
    ) -> tuple[int, set[tuple[str, str]], str] | None | str:
        """The cost, first hops and area of the shortest path of ``gid`` to
        ``prefix`` over its own database, with the failure applied or not."""
        dead, fallen, stubs = self._failed_addresses() if failed else (set(), set(), [])
        dead_routers: set[str] = set()
        if failed:
            for node in self.failed_nodes:
                state = self.collected.routing.get(node, {}).get("ospf") if isinstance(node, int) else None
                for process in ((state or {}).get("data") or {}).get("processes") or []:
                    dead_routers.add(str(process.get("router_id") or ""))
        best: tuple[_Cost, set[tuple[str, str]], str] | None = None
        for process in data.get("processes") or []:
            root = str(process.get("router_id") or "")
            for area_id, area in sorted((process.get("areas") or {}).items()):
                externals = process.get("externals") or []
                key = (area_id, prefix, failed, repr(area), repr(externals))
                if key not in self._areas:
                    self._areas[key] = _shortest(area, externals, prefix, dead, fallen, dead_routers, stubs)
                paths = self._areas[key]
                if isinstance(paths, str):
                    return paths
                found = paths.get(root)
                if found is not None and (best is None or found[0] < best[0]):
                    best = (found[0], set(found[1]), area_id)
                elif best and found and found[0] == best[0]:
                    best[1].update(found[1])
        if not best:
            return None
        rank, external, cost = best[0]
        return (external if rank == 3 else cost), best[1], best[2]

    def _ospf_evidence(self, gid: Any, data: dict, prefix: str) -> str:
        """An LSA alone does not establish that its source survives."""
        config = self._config(gid)
        if config and config.ospf_limits:
            return f"{self.label(gid)} uses an OSPF virtual or sham link, filter or summary that is not modelled."
        for process in data.get("processes", []):
            routers = {}
            advertisements = list(process.get("externals", []))
            for area in process.get("areas", {}).values():
                routers.update({r["id"]: r for r in area.get("routers", [])})
                advertisements.extend(area.get("summaries", []))
                advertisements.extend(area.get("nssa_externals", []))
            for entry in advertisements:
                if entry.get("prefix") != prefix:
                    continue
                rid = str(entry.get("adv_router") or "")
                addresses = {rid} | {
                    link["data"]
                    for link in routers.get(rid, {}).get("links", [])
                    if link.get("type") != "stub" and link.get("data")
                }
                owners = {g for ip in addresses if (g := self._own_device(ip)) is not None}
                owner = next(iter(owners)) if len(owners) == 1 else None
                if owner in self.failed_nodes:
                    continue  # the whole advertiser is removed by SPF
                border = self._config(owner) if owner is not None else None
                reason = f"The source of the OSPF advertisement of {prefix} from {rid} may have failed."
                if not border or border.ospf_limits or "OSPF" not in border.routing:
                    return f"{reason} Check its area ranges, filters and redistribution."
                network = net(prefix)
                if network is None or owner == gid:
                    return reason
                routes = (self._real(owner)[0] or {}).get("routes") or []
                source, _ = longest_route(routes, network)
                if not source or net(source.get("prefix")) != network:
                    return reason
                if "metric_type" in entry and _protocol(source) == "ospf":
                    return reason  # not evidence of a redistributed source
                decision = self.decide(owner, network)
                if (
                    decision.changed
                    or decision.unknown
                    or decision.stale
                    or any(self._dead(owner, r) for r in equal_routes(routes, source))
                ):
                    return reason
        return ""

    def _ospf_backup(self, gid: Any, prefix: str, found: _Decision, installed_distance: int) -> None:
        """Check that the installed route really kept OSPF out before the failure."""
        data, when, why = self._state(gid, "ospf", "OSPF")
        if not data or not data.get("processes") or self.poison:
            found.unknown = why or self.poison or f"The OSPF database of {self.label(gid)} is incomplete."
            return
        found.unknown = self._ospf_evidence(gid, data, prefix)
        if found.unknown:
            return
        before = self._ospf_paths(gid, data, prefix, failed=False)
        if isinstance(before, str):
            found.unknown = f"In the OSPF area of {self.label(gid)}, {before}."
            return
        if before and _OSPF_DISTANCE <= installed_distance:
            found.unknown = f"The collected OSPF data does not explain the route {self.label(gid)} uses now."
            return
        after = self._ospf_paths(gid, data, prefix, failed=True)
        if isinstance(after, str):
            found.unknown = f"In the OSPF area of {self.label(gid)}, {after}."
        elif after:
            self._install_ospf(gid, prefix, found.routes, found, after, when, _OSPF_DISTANCE)

    def _ospf(
        self, gid: Any, table: list[dict], members: list[dict], found: _Decision, vrf: str
    ) -> tuple[list[dict], bool]:
        label, prefix = self.label(gid), str(members[0].get("prefix"))
        if vrf:
            return self._learned(gid, table, members, found, "An OSPF route in a VRF is not worked out anew.")
        for node in self.failed_nodes:
            if isinstance(node, int) and not self.collected.has(node):
                self.collected.wanted.add(node)
        data, when, why = self._state(gid, "ospf", "OSPF")
        if data is None:
            return self._learned(gid, table, members, found, why)
        why = self._ospf_evidence(gid, data, prefix)
        if why:
            return self._learned(gid, table, members, found, why)
        now = self._ospf_paths(gid, data, prefix, failed=False)
        if isinstance(now, str):
            return self._learned(gid, table, members, found, f"In the OSPF area of {label}, {now}.")
        if now is None or {hop for hop, _here in now[1]} != {str(m.get("next_hop") or "") for m in members}:
            return self._learned(
                gid, table, members, found, f"The collected OSPF data does not explain the route {label} uses now."
            )
        if self.poison:
            return self._learned(gid, table, members, found, f"{self.poison[0].upper()}{self.poison[1:]}.")
        after = self._ospf_paths(gid, data, prefix, failed=True)
        if isinstance(after, str):
            return self._learned(gid, table, members, found, f"In the OSPF area of {label}, {after}.")
        if after is not None and after[:2] == now[:2]:
            if any(self._withdrawn(gid, member) for member in members):
                found.unknown = f"The OSPF database still uses a failed interface of {label}. {_COLLECT}"
            return table, False
        found.changed = True
        table = [r for r in table if all(r is not m for m in members)]
        if after is None:
            read = f"the area {now[2]} database read from {label}" + (f" on {when}" if when else "")
            found.notes.append(f"{label}: OSPF has no path to {prefix} left, worked out from {read}.")
            distance = members[0].get("distance") or _OSPF_DISTANCE
            return self._after_loss(gid, table, prefix, vrf, found, "OSPF", distance)
        if len(members) > len(after[1]):
            count = len(after[1])
            found.notes.append(
                f"{label}: {count} of {len(members)} equal-cost paths to {prefix} "
                f"{'remains' if count == 1 else 'remain'}."
            )
        self._install_ospf(gid, prefix, table, found, after, when, members[0].get("distance"))
        return table, False

    def _install_ospf(
        self,
        gid: Any,
        prefix: str,
        table: list[dict],
        found: _Decision,
        after: tuple[int, set[tuple[str, str]], str],
        when: str,
        distance: int | None,
    ) -> None:
        label = self.label(gid)
        read = f"the area {after[2]} database read from {label}" + (f" on {when}" if when else "")
        names = {str(i.get("ip")): str(i.get("name")) for i in self._interfaces(gid) if i.get("ip")}
        ways = []
        for hop, here in sorted(after[1]):
            if here not in names or self._withdrawn(gid, {"interface": names[here], "next_hop": hop}):
                found.unknown = f"The OSPF path via {hop} cannot be tied to a working interface of {label}. {_COLLECT}"
                return
            entry = route_entry(
                prefix,
                "dynamic",
                next_hop=hop,
                iface=names.get(here, ""),
                metric=after[0],
                distance=distance,
                source="OSPF, recomputed",
            )
            table.append(entry)
            owners = [g for g in self.ip_owner.get(hop, []) if g != gid]
            ways.append(self.label(owners[0]) if len(owners) == 1 else hop)
        found.notes.append(
            f"{label}: OSPF route to {prefix} via {' and '.join(ways)} (cost {after[0]}), recomputed from {read}."
        )

    # ── BGP ────────────────────────────────────────────────────────────────
    def _reaches(self, gid: Any, address: str, depth: int = 0) -> bool | None:
        """Whether ``gid`` still has a way to ``address`` by the routes each
        device holds after the failure; ``None`` when that is not decided."""
        key = (gid, address)
        if key in self._reaching or len(self._reaching) >= 12:
            return None
        self._reaching.add(key)
        try:
            return self._underlay(gid, address, depth)
        finally:
            self._reaching.remove(key)

    def _underlay(self, gid: Any, address: str, depth: int) -> bool | None:
        if gid in self.failed_nodes:
            return False
        if address in self._failed_addresses()[0]:
            return False
        if address in self._addresses(gid):
            return True
        target = net(address)
        if target is None or depth > 12:
            return None
        decision = self.decide(gid, target)
        if decision.unknown or decision.stale:
            return None
        best, _narrower = longest_route(decision.routes, target, "")
        if best is None:
            return False
        if best.get("kind") == "connected":
            owners = self.ip_owner.get(address, [])
            if len(owners) > 1:
                return None
            return not (owners and all(g in self.failed_nodes or self._cut_off(gid, g) for g in owners))
        results: list[bool | None] = []
        members = equal_routes(decision.routes, best, "")
        if len(members) > MAX_PATHS:
            return None
        for member in members:
            owners = [g for g in self.ip_owner.get(str(member.get("next_hop") or ""), []) if g != gid]
            if len(owners) != 1:
                return None
            # A retained static can point at a failed address on a live router.
            if self._dead(gid, member):
                results.append(False)
            else:
                results.append(self._reaches(owners[0], address, depth + 1))
        if all(r is True for r in results):
            return True
        if all(r is False for r in results):
            return False
        return None

    def _own_device(self, address: str) -> Any:
        """The inventory host that holds ``address``; ``None`` for an
        address of no device Plexus reads (a provider's)."""
        owners = [g for g in self.ip_owner.get(address, []) if isinstance(g, int)]
        return owners[0] if len(owners) == 1 else None

    def _speaker(self, gid: Any, prefix: str) -> dict[str, Any] | str:
        data, when, why = self._state(gid, "bgp", "BGP")
        if data is None:
            return why
        label = self.label(gid)
        if not data.get("running"):
            return f"{label} was not running BGP when its routing state was read."
        table = data.get("table") or {}
        if not table.get("read"):
            return f"The BGP table of {label} was not read: {table.get('reason') or 'it is too large'}."
        sessions = [s for s in data.get("sessions") or [] if isinstance(s, dict)]
        paths = []
        for path in table.get("paths") or []:
            if path.get("prefix") != prefix or not path.get("valid"):
                continue
            hop = str(path.get("next_hop") or "")
            origin = "local" if hop == "0.0.0.0" else None  # nosec B104 - a next hop, not a socket bind
            if origin is None:
                # A next hop preserved across iBGP is not the sender. Only
                # infer the session when there is exactly one possibility.
                candidates = [
                    s["peer"]
                    for s in sessions
                    if s.get("established") and self._external(data, s) == (not path.get("internal"))
                ]
                if not path.get("internal") and hop in candidates:
                    candidates = [hop]
                if len(candidates) != 1:
                    return f"Which BGP neighbor sent {label} its path to {prefix} via {hop} is not collected."
                origin = candidates[0]
            paths.append({**path, "frm": origin})
        return {
            "gid": gid,
            "label": label,
            "when": when,
            "local_as": str(data.get("local_as") or ""),
            "sessions": sessions,
            "paths": paths,
            "settings": (self._config(gid) or HostConfig()).bgp,
        }

    def _igp_cost(self, gid: Any, address: str, now: bool) -> int | None:
        """The metric of the route of ``gid`` to ``address``, as it is
        ``now`` or after the failure."""
        target = net(address)
        if target is None:
            return None
        routes = (self._real(gid)[0] or {}).get("routes") or [] if now else self.decide(gid, target).routes
        best, _narrower = longest_route(routes, target, "")
        if best is None:
            return None
        if best.get("kind") == "connected":
            return 0
        return best["metric"] if isinstance(best.get("metric"), int) else None

    def _choose(self, speaker: dict[str, Any], paths: list[dict], now: bool = False) -> dict | None:
        """The best of ``paths`` by the standard order (``now``: with the
        routes underneath as they are now); raises when the choice comes
        down to a step that is not collected."""
        if not paths:
            return None
        settings = speaker["settings"] or {}
        default = int(settings.get("local_pref", _DEFAULT_LOCAL_PREF))

        def keep(left: list[dict], key: Any) -> list[dict]:
            best = min(key(p) for p in left)
            return [p for p in left if key(p) == best]

        left = keep(paths, lambda p: -(p.get("weight") or 0))
        left = keep(left, lambda p: -(p["local_pref"] if p.get("local_pref") is not None else default))
        left = keep(left, lambda p: p.get("frm") != "local")
        left = keep(left, lambda p: len(str(p.get("as_path") or "").split()))
        left = keep(left, lambda p: _ORIGINS.get(str(p.get("origin") or "?"), 2))

        def first_as(path: dict) -> str:
            return (str(path.get("as_path") or "").split() or [""])[0]

        left = [
            p
            for p in left
            if not any(
                (settings.get("always_med") or first_as(q) == first_as(p))
                and (q.get("metric") or 0) < (p.get("metric") or 0)
                for q in left
            )
        ]
        left = keep(left, lambda p: bool(p.get("internal")))
        if len(left) > 1:
            costs = [self._igp_cost(speaker["gid"], str(p.get("next_hop") or ""), now) for p in left]
            if all(c is not None for c in costs):
                lowest = min(c for c in costs if c is not None)
                left = [p for p, c in zip(left, costs, strict=True) if c == lowest]
        if len({(p["next_hop"], p.get("frm")) for p in left}) > 1:
            raise _NotDecided(
                f"The choice of {speaker['label']} between its BGP paths to {left[0]['prefix']} comes down to a step "
                "Plexus does not hold (router ID, the oldest path)."
            )
        return left[0]

    @staticmethod
    def _external(speaker: dict, session: dict) -> bool | None:
        if session.get("external") is not None:
            return bool(session["external"])
        if speaker.get("local_as") and session.get("remote_as"):
            return str(speaker["local_as"]) != str(session["remote_as"])
        return None

    def _reverse_session(self, speaker: dict, session: dict, receiver: dict) -> str:
        """Pair the two ends of this session, not just the two routers."""
        local = str(session.get("local_address") or "")
        source = interface_key(session.get("update_source") or "")
        addresses = self._addresses(speaker["gid"])
        if local:
            addresses = {local}
        elif source:
            addresses = {
                i["ip"]
                for i in self._interfaces(speaker["gid"])
                if i.get("ip") and interface_key(i.get("name") or "") == source
            }
        matches = [
            back
            for back in receiver["sessions"]
            if back.get("established")
            and back.get("peer") in addresses
            and (not back.get("local_address") or back["local_address"] == session["peer"])
            and self._external(receiver, back) == self._external(speaker, session)
        ]
        if len(matches) != 1:
            raise _NotDecided(
                f"The reverse BGP session of {speaker['label']} to {session['peer']} cannot be identified uniquely."
            )
        return str(matches[0]["peer"])

    def _session_lost(self, speaker: dict[str, Any], session: dict) -> bool:
        gid, peer = speaker["gid"], str(session.get("peer") or "")
        local = str(session.get("local_address") or "")
        if local and local in self._failed_addresses()[0]:
            return True
        if interface_key(session.get("update_source") or "") in self.lost_ports.get(gid, set()):
            return True
        owners = self.ip_owner.get(peer, [])
        if owners and all(g in self.failed_nodes for g in owners):
            return True
        if self._withdrawn(gid, {"next_hop": peer}):
            return True
        reached = self._reaches(gid, peer)
        if reached is None:
            raise _NotDecided(
                f"Whether the BGP session of {speaker['label']} to {peer} stays up cannot be shown from the routes "
                "underneath."
            )
        return not reached

    def _bgp_prefix(self, start: Any, prefix: str) -> dict[Any, tuple[dict | None, dict | None]] | str:
        """Per router the best BGP path to ``prefix`` now and after the
        failure, over ``start`` and every collected router its sessions lead
        to; or why that is not decided."""
        key = (start, prefix)
        if key not in self._bgp_results:
            try:
                computed = self._bgp_rounds(start, prefix)
                for gid in computed:
                    self._bgp_results[gid, prefix] = computed
            except _NotDecided as exc:
                self._bgp_results[key] = str(exc)
        return self._bgp_results[key]

    def _bgp_rounds(self, start: Any, prefix: str) -> dict[Any, tuple[dict | None, dict | None]]:
        speakers: dict[Any, dict[str, Any]] = {}
        missing: dict[Any, str] = {}
        queue = [start]
        while queue:
            gid = queue.pop()
            if gid in speakers or gid in missing or gid in self.failed_nodes:
                continue
            found = self._speaker(gid, prefix)
            if isinstance(found, str):
                if gid == start:
                    raise _NotDecided(found)
                missing[gid] = found
                continue
            if len(speakers) >= MAX_SPEAKERS:
                raise _NotDecided(f"More than {MAX_SPEAKERS} BGP routers hold {prefix}: that is not worked out.")
            speakers[gid] = found
            for session in found["sessions"]:
                owner = self._own_device(str(session.get("peer") or ""))
                if session.get("established") and owner is not None:
                    queue.append(owner)

        tables = {gid: list(speaker["paths"]) for gid, speaker in speakers.items()}
        reverse: dict[tuple[Any, str], str] = {}
        lost: dict[Any, set[str]] = {gid: set() for gid in speakers}
        uncertain: dict[tuple[Any, str], _NotDecided] = {}
        for gid, speaker in speakers.items():
            for session in speaker["sessions"]:
                if not session.get("established"):
                    continue
                peer = str(session["peer"])
                other = self._own_device(peer)
                if other in speakers:
                    reverse[gid, peer] = self._reverse_session(speaker, session, speakers[other])
                try:
                    if self._session_lost(speaker, session):
                        lost[gid].add(peer)
                except _NotDecided as exc:
                    uncertain[gid, peer] = exc
        # A TCP session cannot survive if either peer loses the return route.
        for (gid, peer), mine in reverse.items():
            other = self._own_device(peer)
            if reverse.get((other, mine)) != peer:
                raise _NotDecided(f"The BGP session endpoints for {mine} and {peer} disagree.")
            if peer in lost[gid]:
                lost[other].add(mine)
        for (gid, peer), error in uncertain.items():
            if peer not in lost[gid]:
                raise error
        for gid, speaker in speakers.items():
            kept = []
            for path in tables[gid]:
                hop = str(path.get("next_hop") or "")
                if path["frm"] in lost[gid]:
                    continue
                if path["frm"] != "local" and hop != path["frm"]:
                    reached = self._reaches(gid, hop)
                    if reached is None:
                        raise _NotDecided(
                            f"Whether {speaker['label']} still reaches {hop}, the next hop of its BGP path to "
                            f"{prefix}, cannot be shown."
                        )
                    if not reached:
                        continue
                kept.append(path)
            tables[gid] = kept
        flagged = {gid: next((p for p in s["paths"] if p.get("best")), None) for gid, s in speakers.items()}
        # Even when no session went down, a new IGP cost can change the best path.
        for gid, speaker in speakers.items():
            label = speaker["label"]
            if speaker["settings"] is None:
                raise _NotDecided(
                    f"The BGP settings of {label} are not read (no configuration backup, or a platform they are not "
                    "read from), so which path it chooses and sends cannot be shown."
                )
            if speaker["settings"]["unsupported"]:
                raise _NotDecided(
                    f"{label} uses {speaker['settings']['unsupported'][0]}, which the simulation does not work out."
                )
            if not _same(self._choose(speaker, speaker["paths"], now=True), flagged[gid]):
                raise _NotDecided(f"The collected BGP data does not explain the route {label} uses now.")
        current = dict(flagged)
        for round_number in range(BGP_ROUNDS + 1):
            chosen = {gid: self._choose(speakers[gid], tables[gid]) for gid in speakers}
            movers = [gid for gid in speakers if not _same(chosen[gid], current[gid])]
            if not movers:
                break
            if round_number == BGP_ROUNDS:
                raise _NotDecided(f"The BGP routers did not settle on {prefix} in {BGP_ROUNDS} rounds.")
            for gid in movers:
                self._advertise(speakers, missing, tables, lost, gid, chosen[gid], reverse)
            current = chosen
        self._from_collected(speakers, missing, flagged, current, prefix)
        return {gid: (flagged[gid], current[gid]) for gid in speakers}

    def _from_collected(
        self,
        speakers: dict[Any, dict[str, Any]],
        missing: dict[Any, str],
        before: dict[Any, dict | None],
        after: dict[Any, dict | None],
        prefix: str,
    ) -> None:
        """A path a router has from a device of the inventory whose own BGP
        table is not collected may be withdrawn out of sight."""
        for gid, speaker in speakers.items():
            for path in (before[gid], after[gid]):
                owner = self._own_device(str((path or {}).get("frm") or ""))
                if owner is not None and owner in missing:
                    raise _NotDecided(
                        f"{speaker['label']} has its BGP path to {prefix} from {self.label(owner)}: {missing[owner]}"
                    )

    def _advertise(
        self,
        speakers: dict[Any, dict[str, Any]],
        missing: dict[Any, str],
        tables: dict[Any, list[dict]],
        lost: dict[Any, set[str]],
        gid: Any,
        best: dict | None,
        reverse: dict[tuple[Any, str], str],
    ) -> None:
        """``gid`` chose ``best`` anew: it withdraws what it sent each
        collected peer and sends the new path where the usual rules send it."""
        sender = speakers[gid]
        label = sender["label"]
        for session in sender["sessions"]:
            peer = str(session.get("peer") or "")
            if not session.get("established") or peer in lost[gid]:
                continue
            other = self._own_device(peer)
            if other is None or other in self.failed_nodes:
                continue  # a provider: what it holds is not simulated
            if other in missing:
                raise _NotDecided(
                    f"{label} changes the BGP path it sends {self.label(other)}, whose own choice cannot be shown: "
                    f"{missing[other]}"
                )
            receiver = speakers[other]
            mine = reverse[gid, peer]
            if mine in lost[other]:
                continue
            tables[other] = [p for p in tables[other] if p["frm"] != mine]
            if best is None or best["frm"] == peer:
                continue
            external = session.get("external")
            inside = (str(session.get("remote_as")) == sender["local_as"]) if external is None else not external
            learned_inside = bool(best.get("internal")) and best["frm"] != "local"
            names = _neighbor_setting(sender["settings"], peer)
            if learned_inside and inside:
                clients = sender["settings"]["clients"]
                learned_from = _neighbor_setting(sender["settings"], best["frm"])
                if not any(name in clients for name in (*names, *learned_from)):
                    continue
            if not inside and receiver["local_as"] in str(best.get("as_path") or "").split():
                continue
            policy = _policy(sender["settings"], peer, "out") or _policy(receiver["settings"], mine, "in")
            if policy:
                raise _NotDecided(
                    f"Whether {label} sends its new path to {receiver['label']} depends on {policy}, which is not read."
                )
            own_hop = (
                not inside or best["frm"] == "local" or any(n in sender["settings"]["next_hop_self"] for n in names)
            )
            hop = mine if own_hop else str(best["next_hop"])
            if hop != mine:
                reached = self._reaches(other, hop)
                if reached is None:
                    raise _NotDecided(
                        f"Whether {receiver['label']} reaches {hop}, the next hop of the path {label} sends it, "
                        "cannot be shown."
                    )
                if not reached:
                    continue
            default = int(sender["settings"].get("local_pref", _DEFAULT_LOCAL_PREF))
            tables[other].append(
                {
                    "prefix": best["prefix"],
                    "next_hop": hop,
                    "metric": best.get("metric") if inside else None,
                    "local_pref": (best["local_pref"] if best.get("local_pref") is not None else default)
                    if inside
                    else None,
                    "weight": 0,
                    "as_path": str(best.get("as_path") or "")
                    if inside
                    else f"{sender['local_as']} {best.get('as_path') or ''}".strip(),
                    "origin": best.get("origin") or "",
                    "valid": True,
                    "best": False,
                    "internal": inside,
                    "frm": mine,
                    "sent_by": gid,
                    "sent_from": str(best.get("frm") or ""),
                }
            )

    def _bgp_forwarding(
        self, gid: Any, hop: str, *, failed: bool, seen: frozenset[str] = frozenset()
    ) -> set[tuple[str, str]]:
        """Resolve the control-plane next hop to all forwarding adjacencies."""
        target = net(hop)
        if target is None or hop in seen or len(seen) >= 12:
            raise _NotDecided(f"The BGP next hop {hop} of {self.label(gid)} cannot be resolved.")
        if failed:
            decision = self.decide(gid, target)
            if decision.unknown or decision.stale:
                raise _NotDecided(decision.unknown or decision.stale)
            routes = decision.routes
        else:
            routes = (self._real(gid)[0] or {}).get("routes") or []
        best, _ = longest_route(routes, target)
        if not best or _protocol(best) == "bgp" or best.get("kind") == "blackhole":
            raise _NotDecided(f"No independent route to the BGP next hop {hop} of {self.label(gid)} is known.")
        if best.get("kind") == "connected":
            return {(hop, str(best.get("interface") or ""))}
        ways: set[tuple[str, str]] = set()
        members = equal_routes(routes, best)
        if len(members) > MAX_PATHS:
            raise _NotDecided(f"More than {MAX_PATHS} paths lead to BGP next hop {hop}. The check is incomplete.")
        for member in members:
            via = str(member.get("next_hop") or "")
            if via:
                ways.update(self._bgp_forwarding(gid, via, failed=failed, seen=seen | {hop}))
            elif member.get("interface"):
                ways.add((hop, member["interface"]))
            else:
                raise _NotDecided(f"The forwarding interface for the BGP next hop {hop} is not known.")
        return ways

    def _bgp_backup(self, gid: Any, prefix: str, found: _Decision, installed_distance: int) -> None:
        result = self._bgp_prefix(gid, prefix)
        if isinstance(result, str):
            found.unknown = result
            return
        before, after = result[gid]
        if before and before["frm"] != "local" and _bgp_distance(before, None) <= installed_distance:
            found.unknown = f"The collected BGP data does not explain the route {self.label(gid)} uses now."
            return
        if after is None:
            if before is None:
                found.unknown = f"The collected BGP table does not establish a backup for {prefix}."
            return
        if after["frm"] == "local":
            found.unknown = f"The local BGP advertisement of {prefix} may depend on the route just lost."
            return
        try:
            ways = self._bgp_forwarding(gid, after["next_hop"], failed=True)
        except _NotDecided as exc:
            found.unknown = str(exc)
            return
        found.routes = self._bgp_entries(prefix, after, ways, None)
        found.notes.append(f"{self.label(gid)}: BGP route {prefix} via {after['next_hop']} replaces the lost route.")

    @staticmethod
    def _bgp_entries(prefix: str, path: dict, ways: set[tuple[str, str]], distance: int | None) -> list[dict]:
        return [
            route_entry(
                prefix,
                "dynamic",
                next_hop=hop,
                iface=name,
                metric=path.get("metric") if isinstance(path.get("metric"), int) else None,
                distance=_bgp_distance(path, distance),
                source="BGP, chosen again",
            )
            for hop, name in sorted(ways)
        ]

    def _bgp(
        self, gid: Any, table: list[dict], members: list[dict], found: _Decision, vrf: str
    ) -> tuple[list[dict], bool]:
        label, prefix = self.label(gid), str(members[0].get("prefix"))
        if vrf:
            return self._learned(gid, table, members, found, "A BGP route in a VRF is not worked out anew.")
        for node in self.failed_nodes:
            if isinstance(node, int) and not self.collected.has(node):
                self.collected.wanted.add(node)
        result = self._bgp_prefix(gid, prefix) if not self.poison else f"{self.poison[0].upper()}{self.poison[1:]}."
        if isinstance(result, str):
            if self.failed_nodes or any(self._withdrawn(gid, m) for m in members):
                # A failed device may be where the route comes from, also off the path.
                found.unknown = (
                    f"{label} learned its route to {prefix} by BGP, and whether the failure takes it away is not "
                    f"known: {result}"
                )
                return table, False
            return self._learned(gid, table, members, found, result)
        before, after = result[gid]
        try:
            old = self._bgp_forwarding(gid, str(before["next_hop"]), failed=False) if before else set()
            ways = self._bgp_forwarding(gid, str(after["next_hop"]), failed=True) if after else set()
        except _NotDecided as exc:
            found.unknown = str(exc)
            return table, False
        installed = {str(m.get("next_hop") or "") for m in members}
        if before is None or installed not in ({str(before["next_hop"])}, {addr for addr, _ in old}):
            return self._learned(
                gid, table, members, found, f"The collected BGP data does not explain the route {label} uses now."
            )
        unchanged = _same(before, after) and old == ways
        if (
            unchanged
            and len(ways) == 1
            and installed == {addr for addr, _ in ways}
            and not any(self._withdrawn(gid, member) for member in members)
        ):
            return table, False
        found.changed |= not unchanged
        table = [r for r in table if all(r is not m for m in members)]
        when = self.collected.routing.get(gid, {}).get("bgp", {}).get("captured_at")
        read = f"the BGP table read from {label}" + (f" on {when}" if when else "")
        installed_distance = _bgp_distance(before, members[0].get("distance"))
        if after is None:
            found.notes.append(f"{label}: no BGP path to {prefix} is left, worked out from {read}.")
            return self._after_loss(gid, table, prefix, vrf, found, "BGP", installed_distance)
        distance = members[0].get("distance") if bool(after.get("internal")) == bool(before.get("internal")) else None
        table.extend(self._bgp_entries(prefix, after, ways, distance))
        sender = after.get("sent_by")
        if sender is not None:
            origin = f" from {after['sent_from']}" if after.get("sent_from") not in ("", "local") else ""
            text = f"via {self.label(sender)}, which now prefers its path{origin}"
        else:
            text = f"via {after['next_hop']}"
        path = f" (AS path {after['as_path']})" if after.get("as_path") else ""
        found.notes.append(f"{label}: BGP route {prefix} {text}{path}, chosen again from {read}.")
        if _distance(table[-1]) > installed_distance:
            # A newly preferred iBGP route may lose to a floating static
            # even though the more preferred external route did not.
            return self._after_loss(gid, table, prefix, vrf, found, "BGP", installed_distance)
        return table, False

    # ── The walk ───────────────────────────────────────────────────────────
    def _inbound(self, gid: Any, address: Network) -> str:
        """The Internet handoff is not proof a surviving provider knows our prefix."""
        if not self._modelled(gid):
            return ""
        config = self._config(gid)
        row = self.collected.routing.get(gid, {}).get("bgp")
        if not row and not (config and "BGP" in config.routing):
            return ""
        data, _, why = self._state(gid, "bgp", "BGP")
        if data is None:
            return why
        outside = [
            s
            for s in data.get("sessions", [])
            if s.get("established") and self._external(data, s) and self._own_device(s["peer"]) is None
        ]
        if not outside:
            return ""
        label = self.label(gid)
        missing = []
        for session in outside:
            peer = session["peer"]
            try:
                if self._session_lost({"gid": gid, "label": label}, session):
                    continue
            except _NotDecided as exc:
                return str(exc)
            sent = data.get("advertised", {}).get(peer, {})
            if not sent.get("read"):
                missing.append(peer)
                continue
            for text in sent.get("prefixes", []):
                prefix = net(text)
                if prefix and prefix.prefixlen and contains(prefix, address):
                    return ""
        if missing:
            return (
                f"The routes {label} advertised to the surviving provider at {', '.join(missing)} were not collected."
            )
        return f"No surviving provider is known to have received an advertisement for {address} from {label}."

    def _internet(self, at: _Arrival, walk: _Walk) -> _Arrival | None:
        following = super()._internet(at, walk)
        reason = ""
        if following is not None:
            reason = self._inbound(following.node, walk.flow.dst)
        if not reason and not walk.reply and at.prev is not None and (following or walk.delivered):
            # Replies may enter through a different edge than the original
            # source. Check the address after source translation on exit.
            reason = self._inbound(at.prev, walk.flow.src)
        if reason:
            self._end_hop(walk, walk.hops[-1], UNKNOWN, reason)
            return None
        return following

    def _routes(self, gid: Any, block: dict, dst: Network, vrf: str) -> list[dict]:
        decision = self.decide(gid, dst, vrf)
        self._pending.append(decision)
        # Do not apply the egress rules of a route we cannot establish.
        return [] if decision.unknown else decision.routes

    def _end_hop(self, walk: _Walk, current: dict, status: str, text: str) -> None:
        """End the walk at ``current`` with one item of the simulation; what
        the hop did after its route lookup is not the reason any more."""
        for entry in current["items"]:
            if entry["status"] == BLOCKED and entry["stage"] in (ROUTE, LINK):
                entry["status"] = INFO
        current["items"].insert(0, item(ROUTE, status, SIMULATION, text))
        self.touched.add(id(current))
        walk.ended, walk.delivered = True, False

    def _shared_address(self, gid: Any, interface: dict | None) -> str:
        """An address on ``interface`` that another device holds too (a
        gateway group's)."""
        if interface is None:
            return ""
        name = interface.get("of") or interface.get("name")
        for other in self._interfaces(gid):
            if (other.get("of") or other.get("name")) == name and other.get("ip"):
                if any(g != gid for g in self.ip_owner.get(str(other["ip"]), [])):
                    return str(other["ip"])
        return ""

    def _failed_endpoint(self, walk: _Walk, current: dict) -> bool:
        dst = walk.flow.dst
        address = str(dst.network_address)
        if dst.prefixlen != dst.max_prefixlen or address not in self._failed_addresses()[0]:
            return False
        owners = self.ip_owner.get(address, [])
        if len(owners) > 1:
            kind, holder, told = self._gateway(address)
            if kind == "node" and holder == current["node"] and holder not in self.failed_nodes:
                return False  # the member that answers on it now
            if kind == "none":
                self._end_hop(walk, current, BLOCKED, told)
            else:
                why = told if kind == "unknown" else f"Whether another device takes over {address} is not known."
                self._end_hop(walk, current, UNKNOWN, why)
        else:
            self._end_hop(walk, current, BLOCKED, f"The device or interface holding {address} is down.")
        return True

    def _route_target(
        self,
        gid: Any,
        org_ref: int | None,
        route: dict,
        egress: dict | None,
        interfaces: list[dict],
        items: list[dict],
        source: str,
        public_dst: bool,
    ) -> dict:
        """A next hop several devices share goes to the one that answers on
        it after the failure (``_gateway``)."""
        target = super()._route_target(gid, org_ref, route, egress, interfaces, items, source, public_dst)
        address = str(target.get("via_ip") or "")
        if target.get("node") is None or not address:
            return target
        kind, holder, told = self._gateway(address)
        if kind == "unknown":
            items.append(item(ROUTE, UNKNOWN, SIMULATION, told))
            self._hop_changed = True
            return {**target, "node": None}
        if kind == "none":
            items.append(item(ROUTE, BLOCKED, SIMULATION, told))
            self._hop_changed = True
            return {**target, "node": None}
        if kind == "node" and holder != gid and holder != target["node"]:
            self._hop_changed = True
            if not told and address in self._stays:
                items.append(item(NOTE, INFO, SIMULATION, self._stays[address]))
            return {**target, "node": holder}
        return target

    def _same_place(self, reached: Any, walk: _Walk, on: str = "") -> bool:
        """The member that answers on an address after the failure stands
        for the member the flow was asked about."""
        if super()._same_place(reached, walk, on):
            return True
        for interface in self._interfaces(reached):
            address = str(interface.get("ip") or "")
            if address and walk.dest in self.ip_owner.get(address, []):
                if self._gateway(address)[:2] == ("node", reached):
                    return True
        return False

    def _end_at(self, at: _Arrival, walk: _Walk, status: str, text: str, ingress: str = "") -> None:
        current = self._new_hop(at.node, at.edge, ingress or at.label)
        walk.hops.append(current)
        self._end_hop(walk, current, status, text)

    def _sdwan(self, at: _Arrival, walk: _Walk, block: dict, org_ref: int) -> _Arrival | None:
        if at.node in self.failed_nodes:
            self._end_at(
                at, walk, UNKNOWN,
                f"{self.label(at.node)} is down in this simulation. Whether another SD-WAN edge takes over is unknown.",
            )
            return None
        # Tunnel links name transport colors, not the service ports at either end.
        lost = self.lost_ports.get(at.node)
        if lost and at.first:
            ingress = self._ingress(at, walk.flow, self._interfaces(at.node), block["routes"])
            name = str((ingress or {}).get("name") or "")
            if interface_key(name) in lost:
                self._end_at(
                    at, walk, UNKNOWN,
                    f"The flow enters on {name}, which is down. Whether another gateway takes over is unknown.",
                    name,
                )
                return None
        following = super()._sdwan(at, walk, block, org_ref)
        if lost and walk.delivered:
            current = walk.hops[-1]
            name = current["out"]
            if interface_key(name) in lost:
                self._end_hop(
                    walk, current, UNKNOWN,
                    f"The destination is connected on {name}, which is down. No alternate path is confirmed.",
                )
        return following

    def _device(self, at: _Arrival, walk: _Walk, block: dict, org_ref: int | None) -> _Arrival | None:
        gid = at.node
        label = self.label(gid)
        source = str(walk.flow.src.network_address)
        interfaces = self._interfaces(gid)
        ingress = self._ingress(at, walk.flow, interfaces, (self._real(gid)[0] or {}).get("routes") or [])
        name = str((ingress or {}).get("of") or (ingress or {}).get("name") or "")
        # The address the flow was sent to, when several devices share it:
        # the next hop, or where the flow starts the gateway of its network.
        shared = at.via_ip if at.via_ip and len(self.ip_owner.get(at.via_ip, [])) > 1 else ""
        if not shared and at.first:
            shared = self._shared_address(gid, ingress)
        moved = ""
        if shared:
            kind, holder, told = self._gateway(shared)
            if kind in ("unknown", "none"):
                self._end_at(at, walk, UNKNOWN if kind == "unknown" else BLOCKED, told, name)
                return None
            if kind == "node" and holder != gid:
                there, its_org = self.forwarding(holder)
                if not at.first or holder in self.failed_nodes or not there:
                    why = (
                        f"{self.label(holder)} answers on {shared} after the failure, and no route table or "
                        "configuration is collected for it."
                        if at.first
                        else f"The flow is sent to {label}, and {self.label(holder)} answers on {shared} after the "
                        "failure: how it gets there is not shown."
                    )
                    self._end_at(at, walk, UNKNOWN, why, name)
                    return None
                # A flow that starts behind the gateway starts at the member that holds it now.
                return self._device(replace(at, node=holder), walk, there, its_org)
            if kind == "node":
                moved = told
        if gid in self.failed_nodes:
            pair = self._lone_pair(gid)
            if pair:
                self._end_at(at, walk, UNKNOWN, pair)
            elif at.first and source not in self._addresses(gid):
                cidr = str((ingress or {}).get("cidr") or "")
                others = [
                    g
                    for g in self.nodes
                    if g != gid
                    and g not in self.failed_nodes
                    and cidr
                    and any(i.get("cidr") == cidr for i in self._interfaces(g))
                ]
                if ingress is None:
                    told = (
                        f"{label} is down in this simulation, and it is where {source} enters the network. Its "
                        "interfaces are not collected, so whether another gateway takes over is not known."
                    )
                    self._end_at(at, walk, UNKNOWN, told)
                elif others:
                    told = (
                        f"{label} is down in this simulation, and it is where {source} enters the network. "
                        f"{self._and(others)} also {'holds' if len(others) == 1 else 'hold'} {cidr}, and no "
                        f"gateway address shared with {label} is collected: which gateway {source} uses is not known."
                    )
                    self._end_at(at, walk, UNKNOWN, told)
                else:
                    told = (
                        f"{label} is down in this simulation, and it is where {source} enters the network: no "
                        f"other device on the map holds a gateway for {cidr}."
                    )
                    self._end_at(at, walk, BLOCKED, told)
            else:
                self._end_at(at, walk, BLOCKED, f"{label} is down in this simulation: the flow ends here.")
            return None
        index = len(walk.hops)
        lost = self.lost_ports.get(gid, set())
        if lost and interface_key(name) in lost:
            self._end_at(at, walk, BLOCKED, f"The flow enters {label} by {name}, which is down.", name)
            return None
        # Where the flow starts in a VLAN, what is attached there has to
        # reach this device still (``_segment``).
        vlan = takeover.vlan_of(name) if at.first and self._modelled(gid) else None
        joined = self._segment(gid, vlan, source) if vlan is not None else ("", "")
        if joined[0] in ("unknown", "lost"):
            self._end_at(at, walk, UNKNOWN if joined[0] == "unknown" else BLOCKED, joined[1], name)
            return None
        if lost:
            if str(walk.flow.dst.network_address) in self._addresses(gid):
                current = self._new_hop(gid, at.edge, name)
                if self._failed_endpoint(walk, current):
                    walk.hops.append(current)
                    return None
            # A local address is delivered before the engine consults the
            # routing table. It must not answer on a failed interface.
            block = {
                **block,
                "interfaces": [
                    {**i, "enabled": False, "ip": "", "cidr": ""}
                    if interface_key(i.get("of") or i.get("name") or "") in lost
                    else i
                    for i in interfaces
                ],
            }
        self._pending = []
        self._hop_changed = False
        following = super()._device(at, walk, block, org_ref)
        current = walk.hops[index]
        for told in (moved, joined[1]):
            if told:
                # A takeover that brought the flow here: the path is not the
                # present one, though no route of this device was replaced.
                current["items"].append(item(NOTE, INFO, SIMULATION, told))
                self._say(told)
                self.touched.add(id(current))
        if self._hop_changed:
            self._changed.add(id(current))
            self.touched.add(id(current))
            self._hop_changed = False
        pending, self._pending = self._pending, []
        ended = ""
        for decision in pending:
            for note in decision.notes:
                current["items"].append(item(ROUTE, INFO, SIMULATION, note))
                if note not in self.rules:
                    self.rules.append(note)
            if decision.changed:
                self._changed.add(id(current))
                self.touched.add(id(current))
            if decision.stale:
                self._stale[id(current)] = decision.stale
            ended = ended or decision.unknown
        if any(
            str(current.get(side) or "").lower().startswith(("tunnel", "autovpn", "vpn ")) for side in ("in", "out")
        ):
            ended = f"The network carrying the tunnel at {label} is not collected. Collect its tunnel endpoints."
        if gid in self.unsure and not ended:
            ended = self.unsure[gid] + "."
        if not pending and not walk.delivered and gid in self.lost_ports and block.get("policy_routes"):
            ended = (
                f"{label} routes by policy (a route-map) and loses {self._lost_names(gid)}: what its policy routes "
                "do then is not worked out."
            )
        if ended:
            self._end_hop(walk, current, UNKNOWN, ended)
            return None
        return following

    def _link(self, a: Any, b: Any, items: list[dict], prefer: str = "") -> tuple[Any, bool]:
        edges = self.between.get(frozenset((a, b)), [])
        where = f"Link to {self.label(b)}"
        if not self._cut_direct(a, b):
            return super()._link(a, b, items, prefer)
        self._hop_changed = True
        joined = self._joined(a, b)
        if joined is not None and joined[0] == "up":
            # Their own link is down; the VLAN still joins them over others.
            items.append(item(LINK, OK, where, joined[1]))
            self._say(joined[1])
            return edges[0].get("id"), True
        if joined is not None and joined[0] == "unknown":
            items.append(item(LINK, UNKNOWN, where, joined[1]))
            return edges[0].get("id"), False
        pair = self._lone_pair(b) if b in self.failed_nodes else ""
        if pair:
            items.append(item(LINK, UNKNOWN, where, pair))
            return edges[0].get("id"), False
        text = (
            f"{self.label(b)} is down in this simulation."
            if b in self.failed_nodes
            else f"The link between {self.label(a)} and {self.label(b)} is down in this simulation."
        )
        if joined is not None:
            text += f" {joined[1]}"
        items.append(item(LINK, BLOCKED, where, text))
        return edges[0].get("id"), False

    def _direction(self, walk: _Walk) -> dict[str, Any]:
        """A route that stands only while the path over it is whole
        (``_Decision.stale``) makes the walk unknown once the path ends
        without a rule blocking it, or a later device's route was replaced."""
        hops = walk.hops
        if walk.skipped_paths:
            self.incomplete.add("reply" if walk.reply else "request")
        if walk.delivered and hops:
            # Connected delivery can stop at the owner's neighbor.
            self._failed_endpoint(walk, hops[-1])
        for index, current in enumerate(hops):
            reason = self._stale.get(id(current), "")
            node = current["node"]
            ends = [
                entry
                for each in hops[index:]
                for entry in each["items"]
                if entry["status"] == BLOCKED and entry["stage"] in (ROUTE, LINK)
            ]
            if not reason and ends and node is not None and node not in self.failed_nodes and not self._modelled(node):
                # Lost is claimed only past devices whose routes were worked out.
                reason = (
                    f"What {current['label']} does after the failure is not worked out: its routes are not read "
                    "from a route table over SSH. The path beyond it ends, and whether it takes another is not known."
                )
            if not reason:
                continue
            if not ends and not any(id(each) in self._changed for each in hops[index:]):
                continue
            for each in hops[index:]:
                for entry in each["items"]:
                    if entry["status"] == BLOCKED:
                        entry["status"] = INFO
            self._stale.pop(id(current), None)
            current["items"].append(item(ROUTE, UNKNOWN, SIMULATION, reason))
            self.touched.add(id(current))
        direction = super()._direction(walk)
        if walk.skipped_paths:
            direction.update(
                verdict=UNKNOWN, summary=f"At least {walk.skipped_paths} equal-cost paths were not checked."
            )
        return direction


# ── The result ───────────────────────────────────────────────────────────────


def _paths(direction: dict[str, Any]) -> list[dict[str, Any]]:
    return [direction, *(direction.get("paths") or [])]


def _shape(direction: dict[str, Any], same: dict[Any, Any] | None = None) -> list[str]:
    """What a direction's paths pass. ``same``: the links of a port channel
    that keeps a member (``FailureTracer.bundles``) count as one link."""
    alias = same or {}
    return sorted(
        repr([(h["node"], alias.get(h["edge"], h["edge"]), h["in"], h["out"]) for h in path["hops"]])
        for path in _paths(direction)
    )


def _judge(now: dict[str, Any], after: dict[str, Any], tracer: FailureTracer) -> dict[str, Any] | None:
    """The result of one direction; ``None`` for one not traced either way."""
    if not now["hops"] and not after["hops"]:
        return None
    touched = any(id(h) in tracer.touched for path in _paths(after) for h in path["hops"])
    if (
        not touched
        and after["verdict"] == now["verdict"]
        and (
            (now["verdict"] == ALLOWED and _shape(now, tracer.bundles) == _shape(after, tracer.bundles))
            or (now["verdict"] in (BLOCKED, UNREACHABLE, PARTIAL) and after == now)
        )
    ):
        summary = "No path it takes now crosses what was failed, and no route on it depends on it."
        if after["verdict"] != ALLOWED:
            summary = after["summary"]
        return {"result": NOT_AFFECTED, "summary": summary}
    return {"result": _OF_VERDICT[after["verdict"]], "summary": after["summary"]}


def failed_elements(tracer: FailureTracer) -> list[dict[str, Any]]:
    """What was failed, as a result lists it: a site or a circuit once, with
    its ``parts``."""
    found: list[dict[str, Any]] = []
    wholes: dict[tuple, dict[str, Any]] = {}
    for failure in tracer.failures:
        if failure.origin:
            # A site or a circuit is listed once, with what belongs to it.
            if failure.origin not in wholes:
                kind, key, name = failure.origin
                wholes[failure.origin] = {"kind": kind, "id": key, "label": name, "parts": []}
                found.append(wholes[failure.origin])
            part = tracer.label(failure.node)
            wholes[failure.origin]["parts"].append(f"{part} {failure.interface}" if failure.interface else part)
        elif failure.kind == DEVICE:
            found.append({"kind": DEVICE, "node": failure.node, "label": tracer.label(failure.node)})
        elif failure.kind == INTERFACE:
            label = f"{tracer.label(failure.node)} {failure.interface}"
            found.append({"kind": INTERFACE, "node": failure.node, "interface": failure.interface, "label": label})
        elif failure.kind == MEMBER:
            label = f"{tracer.label(failure.node)} stack member {failure.member}"
            found.append({"kind": MEMBER, "node": failure.node, "member": failure.member, "label": label})
        else:
            edge = next(e for e in tracer._cut if str(e.get("id")) == str(failure.edge))
            label = f"{tracer.label(edge.get('from'))} to {tracer.label(edge.get('to'))}"
            found.append({"kind": LINK_PICK, "edge": edge.get("id"), "label": label})
    return found


def _result(tracer: FailureTracer, present: dict, after: dict) -> dict[str, Any]:
    result: dict[str, Any] = {
        "failed": failed_elements(tracer),
        "result": UNDECIDED,
        "label": RESULTS[UNDECIDED],
        "summary": after["summary"],
        "request": None,
        "reply": None,
        "rules": list(tracer.rules),
        "present": present,
        "simulated": after,
        "notes": [SETTLED],
    }
    if not present["request"]["hops"] and not after["request"]["hops"]:
        # No place to start, an address in several places...: the trace's own answer.
        return result
    request = _judge(present["request"], after["request"], tracer)
    assert request is not None
    # The replies of a request that does not arrive are not traced: no result of their own.
    reply = _judge(present["reply"], after["reply"], tracer) if after["reply"]["hops"] else None
    if (
        reply is None
        and request["result"] in (SURVIVES, NOT_AFFECTED, IN_PART)
        and after["request"]["verdict"] not in (BLOCKED, UNREACHABLE)
    ):
        reply = {"result": UNDECIDED, "summary": after["reply"]["summary"]}
    result["request"], result["reply"] = request, reply
    # Unchanged describes impact, not reachability. Once either direction
    # changes, an existing failure in the other still limits the whole flow.
    if reply is not None and request["result"] != reply["result"]:
        for side, direction in (("request", request), ("reply", reply)):
            if direction["result"] == NOT_AFFECTED and after[side]["verdict"] != ALLOWED:
                direction["result"] = _OF_VERDICT[after[side]["verdict"]]
    worst = request["result"]
    if reply is not None and _RANK[reply["result"]] > _RANK[worst]:
        worst = reply["result"]
        if worst == BLOCKED_NEW and present["reply"] == after["reply"]:
            label, summary = "Replies already blocked", reply["summary"]
        else:
            label, summary = RESULTS[worst], f"Replies: {reply['summary']}"
    else:
        label, summary = RESULTS[worst], request["summary"]
    result["result"], result["label"] = worst, label
    result["summary"] = f"{label}. {summary}"
    if worst == NOT_AFFECTED:
        result["simulated"] = None
    return result


def _combined(results: set[str], present_verdict: str) -> str:
    if NOT_AFFECTED in results and len(results) > 1:
        results = (results - {NOT_AFFECTED}) | {_OF_VERDICT[present_verdict]}
    if len(results) == 1:
        return next(iter(results))
    return UNDECIDED


def simulate(
    sources: dict[str, Any],
    failures: list[Failure],
    collected: Collected,
    source: str,
    destination: str,
    *,
    source_node: Any = None,
    destination_node: Any = None,
    protocol: str = "",
    port: int | None = None,
) -> dict[str, Any]:
    """Trace one flow against the stored map and every undecided failure
    outcome. The caller may load ``collected.wanted`` and retry with the
    same baseline. The primary trace shows one outcome; ``outcomes`` gives
    the assumptions and trace for each when more than one was possible."""
    ends = dict(source_node=source_node, destination_node=destination_node, protocol=protocol, port=port)
    key = (id(sources), source, destination, source_node, destination_node, protocol, port)
    tracer = FailureTracer(sources, failures, collected)
    if collected.present is None or collected.present_key != key:
        base = Tracer(
            sources["graph"],
            sources["snapshots"],
            sources["clouds"],
            sources["host_forwarding"],
            sources["subnets"],
            placements=sources.get("placements"),
        )
        collected.present = base.trace(source, destination, **ends)
        collected.present_key = key
    present = collected.present
    pending: list[dict] = []
    outcomes: list[dict] = []
    dates: set[str] = set()
    counts = {"request": 0, "reply": 0}
    while True:
        after = tracer.trace(source, destination, **ends)
        outcome = _result(tracer, present, after)
        outcome["assumptions"] = tracer.assumptions
        outcomes.append(outcome)
        dates.update(tracer.dates)
        pending.extend(tracer.alternatives)
        for side in counts:
            if after[side]["hops"]:
                counts[side] += len(_paths(after[side]))
            if side in tracer.incomplete:
                counts[side] = MAX_PATHS + 1
        if not pending or max(counts.values()) + len(pending) > MAX_PATHS:
            break
        tracer = FailureTracer(sources, failures, collected, pending.pop())

    result = dict(next((o for o in outcomes if o["simulated"] is not None), outcomes[0]))
    result.pop("assumptions")
    result["oldest_capture"] = min(dates, default=None)
    if len(outcomes) > 1:
        result["outcomes"] = [
            {k: v for k, v in outcome.items() if k not in ("present", "failed", "notes")} for outcome in outcomes
        ]
        result["rules"] = list(dict.fromkeys(rule for outcome in outcomes for rule in outcome["rules"]))
        for side in counts:
            directions = [o[side] for o in outcomes if o[side] is not None]
            if directions:
                result[side] = {
                    "result": _combined({d["result"] for d in directions}, present[side]["verdict"]),
                    "summary": " ".join(dict.fromkeys(d["summary"] for d in directions)),
                }
        overall = _combined({o["result"] for o in outcomes}, present["verdict"])
        label = RESULTS[overall]
        if overall == BLOCKED_NEW:
            # The outcomes may agree that traffic is blocked but differ on where.
            labels = {o["label"] for o in outcomes if o["result"] == overall}
            label = labels.pop() if len(labels) == 1 else "Blocked"
        result["result"], result["label"] = overall, label
        result["summary"] = f"{label}. " + " ".join(
            f"{' '.join(o['assumptions'])} {o['summary']}" for o in outcomes
        )
    if pending or max(counts.values()) > MAX_PATHS:
        why = f"More than {MAX_PATHS} paths or possible outcomes must be followed. The check is incomplete."
        result.update(result=UNDECIDED, label=RESULTS[UNDECIDED], summary=why)
        for side in counts:
            if result[side] and (pending or counts[side] > MAX_PATHS):
                result[side] = {"result": UNDECIDED, "summary": why}
    return result
