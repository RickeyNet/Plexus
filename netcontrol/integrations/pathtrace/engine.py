"""The tracer: a flow between two addresses, hop by hop, both ways.

``Tracer`` walks a flow over the merged topology graph (what
``GET /api/topology`` returns) using the ``forwarding`` block of each device
(``netcontrol.integrations.meraki.forwarding``), the cloud engines for VPCs
and VNets (``cloud``) and the blocks built for inventory hosts
(``inventory``). At every device it applies, in this order:

  1. destination NAT (a reply is translated back by the request's session)
  2. the rule sets applied to traffic coming in on that kind of interface
  3. a policy-based route bound to the ingress interface
     (``policy_routes``), else the route lookup: longest prefix, then
     connected, static, policy-based, VPN and dynamic, default; then the
     lower metric
  4. the rule sets applied on the way out, and those applied to all traffic
     (FTD access control, which matches the zones of both interfaces)
  5. source NAT (on the way to another device; a BIG-IP's also where it
     delivers the flow itself); out into a device's own network that was not collected
     (an interface with ``behind_ip``), the device's local address: where a
     client table placed it (``placements``), else not known. A block with
     an ``egress_policy`` (the Cato Cloud's network rules) decides the
     source of what leaves it to the internet instead: one address, several
     candidates (``Flow.src_options``, each checked where it matters: the
     security groups of a cloud instance) or an unknown public address
     (``Flow.src_unknown``), never the private source it came in with
  6. a policy-based VPN whose protected networks hold both ends, matched
     on the source as NAT left it (as on an ASA or FTD)
  7. the link on the map to the next device (a connected range that is a
     VPC's or VNet's: the one the device is in, or the map links it to; out of an interface with
     ``behind_ip``: the device that answers on that public address, or the
     one that holds the placed address's subnet, with no link on the map)

A device with no forwarding data is passed over the shortest way on the map,
each such hop with one unknown item. What a device applies that was not
collected is listed: as unknown when the device would consult it for this
flow, else as a note the direction's summary repeats.

Where several routes cost the same, every one is walked (``_follow``, up
to ``MAX_PATHS`` walks a direction). The direction shown is the path with
the best verdict, and an item at the hop that has the choice says where the
others lead: a worse one makes the verdict partial or unknown, since the
device picks a path per connection.

Routes are followed by address, so a walk can end in another network that
uses the range of the end asked about. Every place a walk is delivered
compares where it is with that end (``_elsewhere``): delivered elsewhere,
the direction is unreachable (a VPC or VNet) or unknown (a device the path
does not pass), never allowed.

The replies are walked from the destination back, with the addresses the
request left with. Stateful rule sets accept them when the request passed
the same device; stateless ones are matched again. Comparing the two walks
tells whether routing is asymmetric. A request that left with a local
address that was not collected, or one in no collected subnet, has no known
way back: the replies are not traced.

A rule can name what a flow is for (applications, categories, domains) or
who it is from (users and users groups, ``apps``). A trace that asks about
neither reads such a rule by the addresses it resolves to, and as unknown
where it resolves to none; one that asks about an application
(``destination_app``) or a user (``source_user``) decides those criteria
for it (``_names``, ``_source``), in the request only.

A flow that comes in to the Cato Cloud from a connected user's own Client
is from that user, whether or not the trace was asked about one
(``Tracer._seen``): the account's rules are decided for that user, by id,
name and e-mail, and by how the user is connected (``identity.Who``), as
Cato decides them. No other vendor's rules are: they know their users in
their own way, so only a user asked about by name decides those.

Pure (no I/O): the API handler loads the graph, the snapshots, the cloud
engines and the inventory blocks.
"""

from __future__ import annotations

import heapq
import ipaddress
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any

from netcontrol.integrations.cato import network_rules as cato_network_rules
from netcontrol.integrations.meraki.subnets import site_gateways
from netcontrol.integrations.pathtrace import (
    aci,
    apps as trace_apps,
    identity,
    policy_routes,
    ports as port_sets,
    sdwan,
    services as managed_services,
)
from netcontrol.integrations.pathtrace.cloud import CloudAdapter
from netcontrol.integrations.pathtrace.model import (
    ACL,
    ALLOWED,
    BLOCKED,
    EPHEMERAL_PORTS,
    FULL,
    INFO,
    INVENTORY_ORG_REF,
    LINK,
    NAT,
    NEXT_HOP,
    NONE,
    NOTE,
    OK,
    PART,
    PARTIAL,
    POLICY,
    PROVIDER_INVENTORY,
    ROUTE,
    UNKNOWN,
    UNREACHABLE,
    Network,
    contains,
    cover,
    dst_cover,
    equal_routes,
    hop,
    interface_key,
    is_default,
    is_public,
    item,
    longest_route,
    net,
    ports_match,
    protocol_match,
    show,
    verdict_of,
    worst,
)

MAX_HOPS = 32
# How many equal-cost paths of one direction are walked.
MAX_PATHS = 8
EQUAL_COST = "Equal-cost paths"
PROTOCOLS = ("tcp", "udp", "icmp")
STATEFUL_REPLY = "Stateful: the reply of an allowed request is accepted."
_DOWN = ("unreachable", "failed")
_NO_TRAFFIC = ("management",)
_CLOUD_PROVIDERS = ("aws", "azure", "gcp")
# Cloud snapshot nodes the cloud engine does not stand for.
_NOT_CLOUD_HOPS = ("vpn_peer", "external", "appliance", "user", "users")
# Blocked and unreachable both end a flow for certain; on a tie the request's
# verdict is the trace's.
_VERDICT_RANK = {BLOCKED: 3, UNREACHABLE: 3, UNKNOWN: 2, PARTIAL: 1, ALLOWED: 0}
_ALLOWING = ("allow", "trust", "fastpath", "analyze")

# Rule sets a device consults that may be missing from its block, with when
# it consults them and the stage of the item. A missing one the flow meets
# makes that item unknown; any other missing entry is a note.
_MISSING_SETS = {
    "Layer 3 firewall rules": ("lan_in", POLICY),
    "Inbound firewall rules": ("wan_in", POLICY),
    "Site-to-site VPN firewall rules": ("vpn_out", POLICY),
    "Prefilter rules": ("any", POLICY),
    "Access control rules": ("any", POLICY),
    "Security rules": ("any", POLICY),
    "Switch ACL": ("any", ACL),
    # The interface access lists of an inventory host without a configuration backup.
    "Access lists": ("any", ACL),
    "WAN firewall rules": ("wan_traffic", POLICY),
    "Internet firewall rules": ("internet_traffic", POLICY),
    # An Appgate Gateway's entitlements, applied to every flow it forwards.
    "Entitlements": ("any", POLICY),
    "Allowed destinations": ("any", POLICY),
    # What a BIG-IP listens for: it drops a flow no virtual server takes.
    "Virtual servers": ("traffic", POLICY),
}
_STATELESS_MISSING = ("Switch ACL", "Access lists")
# Destination NAT a flow from the WAN may meet.
_MISSING_NAT = ("NAT rules", "1:1 NAT", "Port forwarding", "1:Many NAT")
# Source NAT a flow leaving on the WAN may meet: an MX in routed mode hides
# the source behind its uplink address, and only its collected deployment
# mode says whether it is in that mode.
_MISSING_SNAT = ("Uplink NAT (deployment mode)",)
# Missing entries that only matter to what a remote user's device sends: a
# note on a request from a remote user (``Tracer._from_remote_user``), and
# nothing on any other flow through the device or on the replies.
_USER_NOTES = ("Split Tunnel policy",)
# Nothing at all is known beyond the device: delivery there is not checked.
_DELIVERY_NOTES = ("Everything behind a non-Meraki VPN peer",)
_ROUTE_NOTE_PREFIXES = (
    "Routes learned by",
    "Static routes and dynamic routing",
    "Route table (",
    "Policy-based routes",
    "Routes past the first",
    "Static route to ",
    "Everything behind a non-Meraki VPN peer",
)
# Words kept capitalised in the middle of a sentence.
_PROPER = ("Layer", "Cato", "Meraki", "BGP", "OSPF", "EIGRP", "NAT", "ACL", "WAN", "VPN", "1:1", "1:Many")

_NAT_KINDS = {
    "one_to_one": "1:1 NAT",
    "port_forward": "Port forwarding",
    "one_to_many": "1:Many NAT",
    "vpn_nat": "VPN subnet translation",
    "interface_pat": "Uplink NAT",
    "auto": "Auto NAT",
    "manual_before": "Manual NAT",
    "manual_after": "Manual NAT after auto NAT",
    "pre_rule": "NAT pre-rule",
    "post_rule": "NAT post-rule",
    "static_nat": "Static NAT",
    "destination_nat": "Destination NAT",
    "source_nat": "Source NAT",
    "vip": "Virtual IP",
    "policy_nat": "Policy NAT",
    "central_snat": "Central SNAT",
    "virtual_server": "Virtual server",
    "snat_automap": "SNAT automap",
    "snat_pool": "SNAT pool",
}
_MERAKI_DNAT = ("one_to_one", "port_forward", "one_to_many")
# Source NAT a device applies to a flow it delivers on a connected network
# too (a BIG-IP's, towards a pool member): the replies come back to it.
_DELIVERY_SNAT = ("snat_automap", "snat_pool")
# The evaluators of a block's ``egress_policy``, by its ``kind``.
_EGRESS_POLICIES = {cato_network_rules.KIND: cato_network_rules.trace_egress}
_LINK_WORDS = {
    "vpn": "VPN tunnel",
    "vpn-ipsec": "IPsec tunnel",
    "lldp": "LAN link",
    "cdp": "LAN link",
    "wan": "WAN uplink",
    "cloud": "Cloud attachment",
    "stack": "Stack link",
}
_PROVIDER_NAMES = {
    "meraki": "Meraki organization",
    "fmc": "Cisco FMC",
    "cato": "Cato account",
    "panorama": "Palo Alto Panorama",
    "appgate": "Appgate SDP",
    "opnsense": "OPNsense firewall",
    "cisco_sdwan": "Cisco Catalyst SD-WAN",
    "cisco_aci": "Cisco ACI",
}
# Who reports the state of a link, by the provider of the snapshot it is from.
_REPORTERS = {
    "meraki": "Meraki",
    "fmc": "the FMC",
    "cato": "Cato",
    "panorama": "Panorama",
    "appgate": "Appgate",
    "opnsense": "OPNsense",
    "cisco_sdwan": "Cisco Catalyst SD-WAN Manager",
    "cisco_aci": "Cisco APIC",
    "aws": "AWS",
    "azure": "Azure",
    "gcp": "Google Cloud",
}


@dataclass(frozen=True)
class Flow:
    """The packet as a device sees it: addresses after any NAT so far."""

    src: Network
    dst: Network
    protocol: str
    src_ports: tuple[int, int] | None
    dst_ports: tuple[int, int] | None
    # The addresses the source may have become, when the device that
    # translated it reported several (a Cato network rule that NATs to one
    # of several allocated IPs); ``src`` is the first.
    src_options: tuple[Network, ...] = ()
    # Why the source is a public address nobody reported (``src`` is then
    # every address): the shared address of a Cato PoP. ``""`` otherwise.
    src_unknown: str = ""
    # The application or domain asked about as the destination
    # (``pathtrace.apps``): rules that name applications, categories or
    # domains are decided against it.
    app: trace_apps.Target | None = None
    # Why the destination is an internet address nobody resolved (``dst`` is
    # then every address, and ``app`` says what it is). ``""`` otherwise.
    dst_unknown: str = ""
    # The user the flow is from, asked about by name or e-mail
    # (``apps.user_key``): rules whose source names users or users groups
    # are decided for it (``_source``). ``""`` when none was asked about.
    user: str = ""
    # ``user`` as typed, for texts that say who was asked about.
    user_shown: str = ""
    # All that is known of who the flow is from, on the rule sets of the
    # account that knows it only (``Tracer._seen``).
    who: identity.Who | None = None


@dataclass
class _Arrival:
    """How the flow reaches the next hop."""

    node: Any
    edge: Any = None
    first: bool = False
    kind: str = ""  # "vpn" or "wan" when known from the way it arrives
    label: str = ""  # the hop's "in"
    via_ip: str = ""  # the next-hop address the previous device sent it to
    interface: str = ""  # the ingress interface, when the way it arrives names it
    address: str = ""  # the previous device's address towards this hop
    network: str = ""  # the id of the VPC or VNet a cloud gateway hands the flow to
    prev: Any = None
    service_vpn: str = ""  # Preserved across an SD-WAN tunnel, never inferred at the remote end.


@dataclass
class _Hop:
    """What the steps of one device hop share."""

    hop: dict
    items: list[dict]
    ingress: dict | None
    kind: str
    in_zone: str
    missing: list[str]
    used: set[str]
    # The route item of a lookup that only a default route answered while
    # learned routes are not collected, with its text before that was said.
    default_lookup: tuple[dict, str] | None = None
    # On a device that carries an account-wide rule set: whether the flow is
    # WAN traffic (``True``), internet traffic (``False``) or not known to be
    # either (``None``); see ``Tracer._classify``.
    wan: bool | None = None


@dataclass
class _Walk:
    reply: bool
    dest: Any
    flow: Flow
    sessions: dict[Any, list[dict]]
    request_nodes: set
    hops: list[dict] = field(default_factory=list)
    not_checked: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    delivered: bool = False
    fallback: bool = False
    ended: bool = False
    # Account-wide rule sets already applied (or noted as not collected) in
    # this walk: (organization, rule set name) -> the label of that hop.
    applied: dict[tuple[int | None, str], str] = field(default_factory=dict)
    # The ports the direction asks about (``_asked``).
    asked: port_sets.Asked | None = None
    # The flow left into a device's own network with its local address,
    # which was not collected (``Tracer._local_source``), or left a network
    # with a public address it does not report (``Tracer._egress``): why, in
    # ``source_text`` for the latter.
    source_unknown: bool = False
    source_text: str = ""
    # A known outbound decision is insufficient to decide an SD-WAN NAT round trip.
    sdwan_breakout: bool = False
    # The request left to the internet with the device's local address
    # (``Tracer._direct_source``): the flow keeps the source it started
    # with until it crosses the internet to a place on the map, where it is
    # an unknown public address (``Tracer._internet``).
    direct_source: bool = False
    # Where that local address was placed instead: the index of the hop the
    # walk goes on from, and that hop's node.
    placed_at: int | None = None
    placed_node: Any = None
    # Equal-cost routes: which one to take at a choice (device, VRF, prefix),
    # the first where nothing is said, and the choices met on the way.
    picks: dict[tuple, int] = field(default_factory=dict)
    choices: list[_Choice] = field(default_factory=list)
    skipped_paths: int = 0


@dataclass
class _Choice:
    """Several equal-cost routes at one hop of a walk."""

    key: tuple
    routes: list[dict]
    taken: int
    item: dict  # the hop's item, worded once the other paths are walked


_public = is_public


def _public_dst(flow: Flow) -> bool:
    """Whether the flow's destination is reached over the internet: an
    application whose address is not known always is."""
    return bool(flow.dst_unknown) or _public(flow.dst)


def _dst_text(flow: Flow) -> str:
    """The destination as a sentence names it: the application when its
    address is not known."""
    return flow.app.name if flow.dst_unknown and flow.app is not None else show(flow.dst)


def _dst(cidrs: list[str] | None, flow: Flow) -> int:
    """How much of the flow's destination ``cidrs`` covers (``dst_cover``)."""
    return dst_cover(cidrs, flow.dst, bool(flow.dst_unknown))


def _names(rule: dict, flow: Flow, reply: bool) -> tuple[int, int, list[str], list[str], set[str]]:
    """How a rule's destination and application criteria cover the flow:
    ``(destination, application, reasons, matched_on, consumed)``.

    With no application asked about (or in the replies), the destination is
    the rule's ``dst`` and the names the rule matches on stay in its
    ``unresolved`` list, as they always were. With one (``Flow.app``), a
    rule's ``dst_names`` are alternatives to its ``dst_cidrs`` and its
    ``app_names`` narrow it further (each ``group`` of them must match),
    each decided by ``apps.match``:
    ``reasons`` says why a criterion that may match cannot be decided,
    ``matched_on`` names those that match, and ``consumed`` is the
    ``unresolved`` entries they stand for, which no longer count."""
    destination = _dst(rule.get("dst"), flow)
    if flow.app is None or reply:
        return destination, FULL, [], [], set()
    reasons: list[str] = []
    matched: list[str] = []
    consumed: set[str] = set()
    application = FULL
    names = rule.get("dst_names")
    if isinstance(names, list) and names:
        results = [(_dst(rule.get("dst_cidrs") or [], flow), "", "")]
        results += [(*trace_apps.match(c, flow.app), str(c.get("text") or "")) for c in names if isinstance(c, dict)]
        destination, why, hit = trace_apps.any_of(results)
        reasons += why
        matched += hit
        consumed.update(str(c.get("text") or "") for c in names if isinstance(c, dict))
    narrowing = rule.get("app_names")
    if isinstance(narrowing, list) and narrowing:
        grouped = [
            (str(c.get("group") or ""), _dst(c.get("cidrs") or [], flow), "", str(c.get("text") or ""))
            if c.get("kind") == trace_apps.ADDRESS
            else (str(c.get("group") or ""), *trace_apps.match(c, flow.app), str(c.get("text") or ""))
            for c in narrowing
            if isinstance(c, dict)
        ]
        application, why, hit = trace_apps.all_groups(grouped)
        reasons += why
        matched += hit
        consumed.update(str(c.get("text") or "") for c in narrowing if isinstance(c, dict))
    return destination, application, reasons, matched, consumed


def _who(flow: Flow) -> identity.Who:
    """Who a flow is from: what its account knows of that (``Flow.who``),
    else the user asked about."""
    return flow.who if flow.who is not None else identity.who_of(flow.user)


def _source(rule: dict, flow: Flow, reply: bool) -> tuple[int, list[str], list[str], set[str]]:
    """How a rule's source covers the flow: ``(source, reasons, matched_on,
    consumed)``, as ``_names`` says them of the destination.

    With no user known (or in the replies), the source is the rule's
    ``src``, which holds the addresses the users it names have now, and the
    users it cannot resolve stay in its ``unresolved`` list, as they always
    were. With one (``_who``), the users and groups the rule
    names (``src_names``) are alternatives to the addresses its other source
    objects list (``src_cidrs``), each decided for that user
    (``apps.decides_source``, ``apps.source_cover``).

    A rule's user field (``src_users``, as PAN-OS ``source-user``) is a
    condition of its own beside the source addresses: with no user asked
    about its entries stay in ``unresolved``; with one, the flow must match
    one of them as well as the addresses (``apps.users_cover``)."""
    who = identity.Who() if reply else _who(flow)
    names = rule.get("src_names")
    if trace_apps.decides_source(names, who):
        found, reasons, matched, consumed = trace_apps.source_cover(
            names, who, cover(rule.get("src_cidrs") or [], flow.src)
        )
    else:
        found, reasons, matched, consumed = cover(rule.get("src"), flow.src), [], [], set()
    users = rule.get("src_users")
    if who.known and isinstance(users, list) and users:
        user, why, hit, texts = trace_apps.users_cover(users, who)
        found = min(found, user)
        reasons, matched, consumed = [*reasons, *why], [*matched, *hit], consumed | texts
    return found, reasons, matched, consumed


@dataclass(frozen=True)
class _Fit:
    """How a rule, or an exception of one, fits a flow, its protocol and
    ports aside: how much of the flow it covers; why an application
    (``what``) or identity (``who``) criterion it names may match; the
    criteria that do (``on``, ``by``); and what else it matches on that
    Plexus cannot evaluate (``unresolved``)."""

    cover: int
    what: list[str]
    who: list[str]
    on: list[str]
    by: list[str]
    unresolved: list[str]

    @property
    def undecided(self) -> bool:
        return bool(self.what or self.who or self.unresolved)


def _fit(rule: dict, flow: Flow, reply: bool, in_zone: str = "", out_zone: str = "") -> _Fit:
    """``_names``, ``_source``, the zones and the conditions of a rule
    together. Its exceptions are for ``_excepted`` to decide."""
    destination, application, what, on, consumed = _names(rule, flow, reply)
    source, who, by, identities = _source(rule, flow, reply)
    holds, settled = (True, []) if reply or flow.who is None else identity.conditions(rule.get("conditions"), flow.who)
    left = {str(e.get("text") or "") for e in rule.get("exceptions") or [] if isinstance(e, dict)}
    decided = consumed | identities | left | set(settled)
    return _Fit(
        cover=min(
            source,
            destination,
            application,
            _zones(rule.get("src_zones") or [], in_zone),
            _zones(rule.get("dst_zones") or [], out_zone),
            _established(rule, flow, reply),
            FULL if holds else NONE,
        ),
        what=what,
        who=who,
        on=on,
        by=by + settled,
        unresolved=[str(u) for u in rule.get("unresolved") or [] if str(u) not in decided],
    )


def _exceptions(rule: dict, flow: Flow, reply: bool) -> list[tuple[dict, _Fit]]:
    """The exceptions of a rule that can take traffic of the flow out of
    it, each with how it fits the flow."""
    found = [(e, _fit(e, flow, reply)) for e in rule.get("exceptions") or [] if isinstance(e, dict)]
    return [(e, fit) for e, fit in found if fit.cover != NONE]


def _port_match(rule: dict, fit: _Fit, flow: Flow, reply: bool) -> tuple[port_sets.Match, list[tuple[dict, _Fit]]]:
    """A rule as ``pathtrace.ports`` reads it, and the exception, with how
    it fits the flow, that each of its ``exceptions`` is one service of."""
    service, other = ("src_ports", "dst_ports") if reply else ("dst_ports", "src_ports")
    exceptions, owners = [], []
    for exception, left in _exceptions(rule, flow, reply):
        for entry in exception.get("services") or [["any", "any"]]:
            protocol, ports = (list(entry) + ["any", "any"])[:2]
            exceptions.append(port_sets.Match(left.cover, str(protocol), str(ports), "", unresolved=left.undecided))
            owners.append((exception, left))
    match = port_sets.Match(
        cover=fit.cover,
        protocol=str(rule.get("protocol") or ""),
        ports=str(rule.get(service) or ""),
        action="" if rule.get("opaque") else str(rule.get("action") or ""),
        other_ports=str(rule.get(other) or ""),
        unresolved=fit.undecided,
        exceptions=tuple(exceptions),
    )
    return match, owners


def _excepted(
    match: port_sets.Match, owners: list[tuple[dict, _Fit]], shares: port_sets.Shares
) -> tuple[str, bool, list[str]]:
    """What the exceptions of a rule do to the traffic of the flow it would
    decide: ``(the words for those that take all of it out, whether they
    take out a part, a clause for each that may take some of what is left)``."""
    found = shares.excepted(match)
    if found.all:
        texts = list(dict.fromkeys(str(owners[i][0].get("text") or "exception") for i in found.by))
        return f"{_and(texts)} {'exclude' if len(texts) > 1 else 'excludes'} this flow", False, []
    doubts: list[str] = []
    for i in found.doubted:
        exception, fit = owners[i]
        why = [*fit.who, *fit.what]
        if fit.unresolved:
            why.append(f"it matches on {', '.join(fit.unresolved)}, which Plexus cannot evaluate")
        text = str(exception.get("text") or "exception")
        doubts.append(f"has {text}, which may exclude this flow: {'; '.join(why)}")
    return "", found.part, list(dict.fromkeys(doubts))


def _applies(applies: str, classes: set, wan: bool | None) -> bool:
    """Whether a rule set that ``applies`` to a class of traffic is
    consulted at a step that handles ``classes``. ``traffic`` is every flow
    a device takes in: a Cato WAN firewall applies to WAN traffic
    (``wan_traffic``), its Internet firewall to internet traffic
    (``internet_traffic``), as the device's routes class the flow (``wan``,
    from ``Tracer._classify``)."""
    if applies == "wan_traffic":
        return "traffic" in classes and wan is True
    if applies == "internet_traffic":
        return "traffic" in classes and wan is False
    return applies in classes


def _account_wide(applies: str) -> bool:
    """Whether a rule set is one policy of a whole account, enforced once
    per flow (Cato's, at the PoP the flow enters by), rather than one of
    each device that carries it."""
    return applies in ("wan_traffic", "internet_traffic")


def _pair(a: Any, b: Any) -> frozenset:
    return frozenset((a, b))


def _blocked(items: list[dict]) -> bool:
    return any(i["status"] == BLOCKED for i in items)


def _not_collected(names: list[str]) -> str:
    """``routes learned by BGP are not collected``."""
    verb = "are" if len(names) > 1 or _plural(names[0]) else "is"
    return f"{', '.join(_sentence_item(n) for n in names)} {verb} not collected"


def _and(names: list[str]) -> str:
    """``A``, ``A and B``, ``A, B and C``."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


_PLURAL_WORDS = ("rules", "routes", "policies", "lists", "ranges", "groups", "objects", "servers")


def _plural(name: str) -> bool:
    """Whether a not-collected entry reads as a plural (``rules are``)."""
    head = name.split(" (", 1)[0]
    return " and " in head or any(word in _PLURAL_WORDS for word in head.lower().split())


def _sentence_item(name: str) -> str:
    """``name`` as it reads in the middle of a sentence."""
    if not name or name.startswith(_PROPER) or (len(name) > 1 and name[1].isupper()):
        return name
    return name[0].lower() + name[1:]


def _route_note(name: str) -> bool:
    return name.startswith(_ROUTE_NOTE_PREFIXES)


def _iface_class(interface: dict | None) -> str:
    kind = (interface or {}).get("kind") or ""
    if kind == "wan":
        return "wan"
    if kind == "tunnel":
        return "vpn"
    return "lan"


def _zones(zones: list[str], zone: str) -> int:
    if not zones:
        return FULL
    if not zone:
        return PART
    return FULL if zone.lower() in {str(z).lower() for z in zones} else NONE


def _family(action: str) -> str:
    if action in _ALLOWING:
        return "allow"
    return "deny" if action == "deny" else action


# How many of a rule's addresses its text lists (a table read from a
# firewall can hold thousands).
_LISTED = 8


def _addresses_text(cidrs: list[str] | None) -> str:
    """A rule's addresses as text, the first ``_LISTED`` and how many more."""
    found = list(cidrs or ["any"])
    if len(found) <= _LISTED:
        return ", ".join(found)
    return f"{', '.join(found[:_LISTED])} and {len(found) - _LISTED} more"


def _source_text(rule: dict) -> str:
    """A rule's source as text: the users and groups it names (``_source``)
    by name, not as the addresses they have now, and its addresses."""
    names = [str(c.get("text") or "") for c in rule.get("src_names") or [] if isinstance(c, dict)]
    return _addresses_text([*names, *(rule.get("src_cidrs") or [])] if names else rule.get("src"))


def _describe(rule: dict) -> str:
    """``deny tcp 10.1.30.0/24 → 10.0.0.0/8 443``."""
    parts = [str(rule.get("action") or ""), str(rule.get("protocol") or "any")]
    src = _source_text(rule)
    dst = _addresses_text(rule.get("dst"))
    if rule.get("src_ports") not in (None, "", "any"):
        src += f" port {rule['src_ports']}"
    parts.append(f"{src} → {dst}")
    parts.append(str(rule.get("dst_ports") or "any"))
    if rule.get("established"):
        parts.append("established")
    zones = []
    if rule.get("src_zones"):
        zones.append(f"from {', '.join(rule['src_zones'])}")
    if rule.get("dst_zones"):
        zones.append(f"to {', '.join(rule['dst_zones'])}")
    text = " ".join(parts)
    if zones:
        text += f", zones {' '.join(zones)}"
    return text


def _rule_name(rule: dict) -> str:
    name = str(rule.get("name") or "").strip()
    comment = str(rule.get("comment") or "").strip()
    label = f"Rule {rule.get('index')}"
    if name:
        label += f" {name}"
    detail = _describe(rule)
    if comment and comment != name:
        detail += f", {comment}"
    return f"{label} ({detail})"


@dataclass(frozen=True)
class _Taken:
    """A rule that decides some of a flow, or may decide it: how it fits
    the flow, and which of its exceptions may take the flow out
    (``_excepted``)."""

    rule: dict
    fit: _Fit
    doubts: list[str]


# What goes past an access control policy (``ports.Past``), as its first rule,
# and what is said of one that nothing is left for.
_NOTHING_LEFT = "Skipped: the prefilter leaves this policy nothing to decide."
_FASTPATH = _Taken({"called": "the prefilter's fastpath", "action": "allow"}, _Fit(FULL, [], [], [], [], []), [])

# What an action does to a flow it decides.
_DOES = {
    "allow": "allows it",
    "trust": "trusts it",
    "fastpath": "fastpaths it: the access control policy is skipped",
    "analyze": "hands it to the access control policy",
    "deny": "denies it",
    "prompt": "prompts the user",
}
# What a rule does to the part of a flow it decides: said of one rule, of several.
_SHARES = {
    "allow": ("allows", "allow"),
    "fastpath": ("fastpaths", "fastpath"),
    "analyze": ("hands the access control policy", "hand the access control policy"),
    "deny": ("denies", "deny"),
    "prompt": ("prompts the user for", "prompt the user for"),
}
# How many rules a text names.
_NAMED = 4


def _action(rule: dict) -> str:
    """What a rule does with the traffic it decides; ``""`` when Plexus
    cannot tell (``opaque``: another access list decides, for one)."""
    return "" if rule.get("opaque") else str(rule.get("action") or "")


def _called(taken: _Taken) -> str:
    """``rule 1``."""
    return str(taken.rule.get("called") or f"rule {taken.rule.get('index')}")


def _rule_names(rules: list[_Taken]) -> list[str]:
    """``rule 1``, ``rule 2``...: a rule read as one entry for each protocol
    or service it names is one rule."""
    return list(dict.fromkeys(map(_called, rules)))


def _listed(names: list[str]) -> str:
    """``rule 1, rule 2, rule 3, rule 4 and 3 more``."""
    return _and(names if len(names) <= _NAMED else [*names[:_NAMED], f"{len(names) - _NAMED} more"])


def _does_to(action: str) -> tuple[str, str]:
    """What rules with this action do to a part of a flow: one, several."""
    kind = action if action in _SHARES else _family(action)
    return _SHARES.get(kind, (f"has the action {kind} for", f"have the action {kind} for"))


def _deciders(rules: list[_Taken]) -> list[str]:
    """``rule 1 and rule 2 deny``: for each kind of action, the rules that
    have it and what they do."""
    kinds: dict[tuple[str, str], list[_Taken]] = {}
    for each in rules:
        kinds.setdefault(_does_to(_action(each.rule)), []).append(each)
    names = {does: _rule_names(each) for does, each in kinds.items()}
    return [f"{_listed(each)} {many if len(each) > 1 else one}" for (one, many), each in names.items()]


def _shared_text(against: list[_Taken], along: list[_Taken], rest: str, whole: str) -> str:
    """How rules share a flow out: ``against`` decide some of it another way
    than the rest goes, ``along`` some of it the same way. ``rest`` says what
    decides what they leave, ``""`` when they leave nothing: ``whole`` is
    all of it, for rules of one kind."""
    each = [*_deciders(against), *_deciders(along)]
    if rest and not against:
        return f"{each[0]} part of it, and {rest}."
    last = rest or f"{each.pop()} {'the rest' if each else whole}"
    return f"{'; '.join([*(f'{found} part of it' for found in each), last])}."


def _open_text(rules: list[_Taken]) -> str:
    """The words that lead from the first of the rules that may apply, and
    why, to what the rule set does where none of them does."""
    first, *others = _rule_names(rules)
    if not others:
        return f"Where {first} does not apply, "
    applies, neither = ("apply", "none of them") if len(others) > 1 else ("applies", "neither")
    return f"Whether {_listed(others)} {applies} is not known either. Where {neither} applies, "


def _may_match(taken: _Taken, flow: Flow) -> str:
    """The text of a rule that matches the flow but for what cannot be
    decided: the identity criteria of its source and its application
    criteria that may match, what else it matches on that Plexus cannot
    evaluate, and its exceptions that may take the flow out."""
    if taken is _FASTPATH:
        return f"{_capital(_called(taken))} may apply to this flow."
    clauses, fit = [], taken.fit
    if fit.who:
        clauses.append(f"may match user {_who(flow).name}: {'; '.join(fit.who)}")
    if fit.what:
        name = flow.app.name if flow.app is not None else "the destination"
        clauses.append(f"may match {name}: {'; '.join(fit.what)}")
    if fit.unresolved:
        clauses.append(f"also matches on {', '.join(fit.unresolved)}, which Plexus cannot evaluate")
    return f"{_rule_name(taken.rule)} {'. It '.join([*clauses, *taken.doubts])}."


def _matches_text(which: str, fit: _Fit, flow: Flow) -> str:
    """The users and applications a rule names that the flow's are."""
    who, text = _who(flow), ""
    if fit.by and who.known:
        text += f" {which} matches user {who.name} on {_and(fit.by)}."
    if fit.on and flow.app is not None:
        text += f" {which} matches {flow.app.name} on {_and(fit.on)}."
    return text


def _outcome_text(
    outcome: port_sets.Outcome, taken: list[_Taken], decided: _Taken | None, action: str, missing: str, flow: Flow
) -> str:
    """What a rule set does with a flow. A rule that may apply comes first
    where that matters, with why it is not known, then what holds where no
    such rule applies: which rules share the flow out, or the one that covers
    all of it (``decided``), and what decides the rest: that rule, the
    default ``action``, or nothing that is known (``missing`` says why, with
    a place for what no rule does). What a rule that may apply decides in
    any case, but for an exception in doubt or by another of its entries, is
    said after it, and one that may apply with the same result is named at
    the end."""
    may = [taken[i] for i in outcome.may]
    in_doubt = _rule_names(may)
    against, along, certain = (
        [taken[i] for i in found if (_called(taken[i]) in in_doubt) is doubted]
        for found, doubted in ((outcome.against, False), (outcome.along, False), (outcome.certain, True))
    )
    deciding = [*(taken[i] for i in (*outcome.against, *outcome.along)), *([decided] if decided else [])]
    idle = [n for n in _rule_names([taken[i] for i in outcome.idle]) if n not in {*in_doubt, *_rule_names(deciding)}]
    if outcome.rest and (against or decided):
        along = []  # They go the way of the rest, which is said.
    shown = [*against, *along]
    opaque = _small(_may_match(decided, flow))[:-1] if decided and decided.rule.get("opaque") else ""
    if shown:
        rest, by = "", _called(decided) if decided else "the default action"
        if outcome.rest and (opaque or missing):
            rest = opaque or missing.format("decides the rest")
        elif outcome.rest and not against:
            rest = f"{by} the rest"
        elif outcome.rest and action in ("allow", "trust", "deny"):
            rest = f"the rest is {'denied' if action == 'deny' else 'allowed'} by {by}"
        elif outcome.rest:
            rest = f"{by} {_does_to(action)[0]} the rest"
        # Where a rule that may apply does not, what it leaves is theirs.
        text = _shared_text(against, along, rest, "it" if may else "all of it")
        by_address = _rule_names([t for t in against if t.fit.cover == PART])
        if by_address and flow.dst_unknown:
            named = _listed(by_address) if len(_rule_names(against)) > 1 else "it"
            text += f" {flow.dst_unknown}, and {named} {'name' if len(by_address) > 1 else 'names'} internet addresses."
        named_first = [*shown[:_NAMED], *([decided] if decided else [])]
        text += "".join(dict.fromkeys(_matches_text(_capital(_called(t)), t.fit, flow) for t in named_first))
    elif opaque:
        text = f"{opaque}."
    elif decided:
        does = _DOES.get(action, action)
        text = f"{_rule_name(decided.rule)}{'' if may else ':'} {does}.{_matches_text('It', decided.fit, flow)}"
    elif missing:
        text = f"{missing.format('matches')}."
    else:
        text = f"the default action {'denies' if action == 'deny' else 'allows'} it."
        if not may:
            text = f"no rule {'is known to match' if idle else 'matches'}: {text}"
    if may:
        text = f"{_may_match(may[0], flow)} {_open_text(may)}{_small(text)}"
        if certain:
            text += f" In any case, {'; '.join(f'{each} part of it' for each in _deciders(certain))}."
    elif not shown:
        text = _capital(text)
    if idle:
        text += f" {_capital(_listed(idle))} may also apply, with the same result."
    return text


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _small(text: str) -> str:
    return text[:1].lower() + text[1:]


# The verdicts as words within a sentence.
_VERDICT_TEXT = {
    ALLOWED: "allowed",
    BLOCKED: "blocked",
    UNREACHABLE: "no path",
    UNKNOWN: "not decided",
    PARTIAL: "allowed in part",
}


def _verdict_counts(verdicts: list[str]) -> str:
    """``3 allowed, 1 blocked``, the best first."""
    ranked = sorted(set(verdicts), key=lambda v: (_VERDICT_RANK[v], v))
    return ", ".join(f"{verdicts.count(v)} {_VERDICT_TEXT[v]}" for v in ranked)


def _way(route: dict) -> str:
    """``via 10.0.0.4 on Vlan20``: where a route sends the flow."""
    hop_ip, name = str(route.get("next_hop") or ""), str(route.get("interface") or "")
    if not hop_ip:
        return f"out of {name}" if name else "with no next hop"
    return f"via {hop_ip}" + (f" on {name}" if name else "")


def _translate(network: Network, original: list[str], translated: list[str], interface_ip: str) -> Network | None:
    """``network`` after a NAT rule mapping ``original`` to ``translated``:
    a range maps address by address onto a range of the same size; a single
    address takes everything; ``["interface"]`` is ``interface_ip``."""
    target = str(translated[0]).strip().lower() if translated else ""
    if target == "interface":
        return net(interface_ip) if interface_ip else None
    mapped = net(target)
    if mapped is None:
        return None
    if mapped.prefixlen == mapped.max_prefixlen:
        return mapped
    base = next((n for n in (net(c) for c in original) if n is not None and contains(n, network)), None)
    if base is None or base.prefixlen != mapped.prefixlen or base.version != mapped.version:
        return mapped
    offset = int(network.network_address) - int(base.network_address)
    return ipaddress.ip_network((int(mapped.network_address) + offset, network.prefixlen))


def _port_of(raw: Any) -> tuple[int, int] | None:
    text = str(raw or "").strip()
    return (int(text), int(text)) if text.isdigit() else None


def _asked(flow: Flow, reply: bool) -> port_sets.Asked:
    """The ports a direction asks about: in a reply the service port is the
    source port. The client's port is the ephemeral range, as it is when one
    TCP or UDP port is asked about."""
    service, client = (flow.src_ports, flow.dst_ports) if reply else (flow.dst_ports, flow.src_ports)
    if client is None and not flow.protocol:
        client = EPHEMERAL_PORTS
    return port_sets.Asked(flow.protocol, service, client)


def _established(rule: dict, flow: Flow, reply: bool) -> int:
    """How much of the flow an ``established`` rule can match: none of a
    request (its first packet opens the connection), all of a TCP reply."""
    if not rule.get("established"):
        return FULL
    return NONE if not reply or flow.protocol not in ("tcp", "") else FULL


# Where a snapshot keeps the users its source knows (``remote_users.DIRECTORY_KEY``,
# in a module the browser does not get).
_USER_DIRECTORY = "remote_user_directory"
# How many a tracer remembers (``_seen``): a sweep can ask about every user of an account.
_KEPT_WHO = 500
# How the note starts that says an account does not have the user asked about.
UNKNOWN_USER_NOTE = "No user collected from "


def _recorded_identity(node: dict) -> dict[str, str]:
    """Who a connected user is, from the details of its node: what a
    snapshot collected before nodes carried an ``identity`` has."""
    rows: dict[str, str] = {}
    for section in node.get("sections") or []:
        if isinstance(section, dict) and section.get("title") == "Remote user" and section.get("kind") == "kv":
            rows = {str(row[0]): str(row[1]) for row in section.get("rows") or [] if len(row) == 2}
            break
    return {"id": rows.get("User ID", ""), "name": rows.get("User", ""), "email": rows.get("Email", "")}


def graph_refs(
    nodes: dict[Any, dict],
) -> tuple[dict[tuple[int, str], Any], dict[Any, list[tuple[int, str, str]]]]:
    """Snapshot node ``(org_ref, node_id)`` -> graph node, through ``meraki``
    and then ``also_refs`` (an inventory host also under its own id), and
    graph node -> its snapshot refs ``(org_ref, node_id, provider)``."""
    graph_of: dict[tuple[int, str], Any] = {}
    refs_of: dict[Any, list[tuple[int, str, str]]] = {}
    for gid, node in nodes.items():
        ref = node.get("meraki")
        if isinstance(ref, dict):
            key = (int(ref["org_ref"]), str(ref["node_id"]))
            graph_of.setdefault(key, gid)
            refs_of.setdefault(gid, []).append((*key, str(ref.get("provider") or "meraki")))
    for gid, node in nodes.items():
        for ref in node.get("also_refs") or []:
            key = (int(ref["org_ref"]), str(ref["node_id"]))
            graph_of.setdefault(key, gid)
            refs_of.setdefault(gid, []).append((*key, str(ref.get("provider") or "")))
        # The subnets of an inventory host name it by its id.
        if isinstance(gid, int) or node.get("in_inventory"):
            graph_of.setdefault((INVENTORY_ORG_REF, str(gid)), gid)
    return graph_of, refs_of


# The kinds of the subnet index only a cloud network (a VPC or VNet) has:
# one of its subnets, and the private address of a machine or service in it.
_CLOUD_SUBNET_KINDS = ("subnet", "host")


class Tracer:
    """A path tracer over one merged topology graph."""

    def __init__(
        self,
        graph: dict,
        snapshots: dict[int, dict],
        clouds: dict[int, Any],
        host_forwarding: dict[int, dict],
        subnets: list[dict],
        *,
        placements: dict[Any, dict] | None = None,
    ) -> None:
        self.nodes: dict[Any, dict] = {n["id"]: n for n in graph.get("nodes") or [] if isinstance(n, dict)}
        self.snapshots = snapshots
        self._aci: dict[int, aci.Fabric] = {}
        self.host_forwarding = host_forwarding
        self.subnets = [s for s in subnets if isinstance(s, dict)]
        # Graph node -> where the device on its local network was placed
        # (``pathtrace.placement``), for a node whose own network is not collected.
        self.placements: dict[Any, dict] = dict(placements or {})
        # The applications the snapshots list (``apps.catalog_of``), read when first asked for.
        self._app_catalog: list[dict] | None = None
        # The users of an account by id, name and e-mail (``_directory``), read when first asked for,
        # and who the flows are from that entered one so far (``_seen``).
        self._directories: dict[int, identity.Directory] = {}
        self._entered: dict[tuple[int, str, Any, bool], identity.Who] = {}

        self.graph_of, self.refs_of = graph_refs(self.nodes)

        self.snap_nodes: dict[tuple[int, str], dict] = {}
        self.gateways: dict[tuple[int, str], str] = {}
        self.site_names: dict[tuple[int, str], str] = {}
        for org_ref, snapshot in snapshots.items():
            for node in snapshot.get("nodes") or []:
                if isinstance(node, dict):
                    self.snap_nodes[(org_ref, node["id"])] = node
            # The device each site's subnets enter and leave by: the primary of
            # a warm-spare pair, which holds the site's AutoVPN tunnels.
            for site, node_id in site_gateways(snapshot.get("nodes") or []).items():
                self.gateways[(org_ref, site)] = node_id
            for site in snapshot.get("sites") or []:
                self.site_names[(org_ref, site["id"])] = site.get("name") or site["id"]
        # The graph nodes those devices are: among the owners of an address a
        # warm-spare pair shares, the primary is the one to follow.
        self.site_devices: set[Any] = set()
        for (org_ref, _site), node_id in self.gateways.items():
            gid = self.graph_of.get((org_ref, node_id))
            if gid is not None:
                self.site_devices.add(gid)

        # Links that carry traffic, by pair, and the AutoVPN tunnels of each organization.
        self.between: dict[frozenset, list[dict]] = {}
        self.linked: dict[Any, list[Any]] = {}  # node -> the nodes those links join it to
        self.adjacency: dict[Any, list[tuple[Any, int, dict]]] = {}
        self._attachment_ends: set[Any] = set()
        self.tunnels: dict[int, dict[Any, list[tuple[Any, dict]]]] = {}
        for edge in graph.get("edges") or []:
            a, b = edge.get("from"), edge.get("to")
            if a == b or a not in self.nodes or b not in self.nodes or edge.get("protocol") in _NO_TRAFFIC:
                continue
            if _pair(a, b) not in self.between:
                self.linked.setdefault(a, []).append(b)
                self.linked.setdefault(b, []).append(a)
            self.between.setdefault(_pair(a, b), []).append(edge)
            if edge.get("protocol") == "aci-attachment":
                self._attachment_ends.add(a)  # EPG or Out, never a transit switch
            if self._down(edge):
                continue
            cost = 2 if edge.get("protocol") == "vpn-ipsec" else 1
            self.adjacency.setdefault(a, []).append((b, cost, edge))
            if edge.get("provider") == "cisco_sdwan" and edge.get("protocol") == "vpn":
                continue  # A directed BFD session is neither bidirectional nor an AutoVPN link.
            self.adjacency.setdefault(b, []).append((a, cost, edge))
            parts = str(edge.get("id") or "").split(":")
            if edge.get("protocol") == "vpn" and len(parts) > 2 and parts[0] == "meraki":
                try:
                    org = int(parts[1])
                except ValueError:
                    continue
                self.tunnels.setdefault(org, {}).setdefault(a, []).append((b, edge))
                self.tunnels.setdefault(org, {}).setdefault(b, []).append((a, edge))

        # Forwarding data per graph node, and who answers on which address.
        self._blocks: dict[Any, tuple[dict | None, int | None]] = {}
        self.ip_owner: dict[str, list[Any]] = {}
        self.nat_owner: list[tuple[Network, Any]] = []
        for gid, node in self.nodes.items():
            block, _org = self.forwarding(gid)
            addresses = [str(i.get("ip") or "") for i in (block or {}).get("interfaces") or [] if isinstance(i, dict)]
            if isinstance(gid, int) and node.get("ip"):
                addresses.append(str(node["ip"]))
            for address in addresses:
                if address and gid not in self.ip_owner.setdefault(address, []):
                    self.ip_owner[address].append(gid)
            for entry in (block or {}).get("nat") or []:
                if not entry.get("translated_dst") or not entry.get("enabled", True):
                    continue
                for cidr in entry.get("original_dst") or []:
                    public = net(cidr) if str(cidr).lower() not in ("any", "interface") else None
                    if public is not None and public.prefixlen > 0:
                        self.nat_owner.append((public, gid))
            # Addresses the device answers for that no interface has (the
            # virtual servers of a BIG-IP), whatever it does with the flow.
            for cidr in (block or {}).get("virtual_addresses") or []:
                listed = net(cidr)
                if listed is not None and listed.prefixlen > 0:
                    self.nat_owner.append((listed, gid))

        # The clouds, with the instances that are a device the trace follows itself.
        self.clouds: dict[int, CloudAdapter] = {}
        for org_ref, engine in clouds.items():
            snapshot = snapshots.get(org_ref) or {}
            # Every cloud snapshot names its provider; the org_ref fallback is for none.
            provider = str(snapshot.get("provider") or {-2: "azure", -3: "gcp"}.get(org_ref, "aws"))
            handoffs: dict[str, str] = {}
            for (ref_org, node_id), gid in self.graph_of.items():
                if ref_org == org_ref and node_id.startswith(("i:", "vm:")) and self.forwarding(gid)[0] is not None:
                    handoffs[node_id.split(":", 1)[1]] = str(self.nodes[gid].get("label") or gid)
            self.clouds[org_ref] = CloudAdapter(provider, org_ref, engine, snapshot, handoffs)
        # The public addresses of cloud instances answer at their VPC or VNet,
        # which delivers to the private address behind (``CloudAdapter.cross``).
        self.public_names: dict[str, str] = {}
        for adapter in self.clouds.values():
            for public_ip, (network_node, name) in adapter.public_networks().items():
                gid, public_net = self.graph_of.get((adapter.org_ref, network_node)), net(public_ip)
                if gid is not None and public_net is not None:
                    self.nat_owner.append((public_net, gid))
                    self.public_names.setdefault(show(public_net), name)

    # ── Lookups ────────────────────────────────────────────────────────────

    @staticmethod
    def _down(edge: dict) -> bool:
        return str(edge.get("status") or "").lower() in _DOWN

    def _reporter(self, edge: dict) -> str:
        """Who reports the state of a link: the provider of the snapshot the
        edge is from (``meraki:<org_ref>:<edge id>``), else *the source*."""
        parts = str(edge.get("id") or "").split(":")
        if len(parts) > 2 and parts[0] == "meraki":
            try:
                snapshot = self.snapshots.get(int(parts[1])) or {}
            except ValueError:
                snapshot = {}
            return _REPORTERS.get(str(snapshot.get("provider") or "meraki"), "the source")
        return "the source"

    def forwarding(self, gid: Any) -> tuple[dict | None, int | None]:
        """The forwarding block of a graph node and the organization it
        comes from: its own snapshot node's, else a node collapsed into it,
        else the inventory host's."""
        if gid in self._blocks:
            return self._blocks[gid]
        found: tuple[dict | None, int | None] = (None, None)
        for org_ref, node_id, provider in self.refs_of.get(gid, []):
            block = (self.snap_nodes.get((org_ref, node_id)) or {}).get("forwarding")
            if isinstance(block, dict):
                found = (block, org_ref)
                break
            if provider in ("cisco_sdwan", "cisco_aci"):
                # A system IP on an imported edge is not evidence of a connected network.
                found = (None, org_ref)
                break
        if found == (None, None) and isinstance(gid, int) and isinstance(self.host_forwarding.get(gid), dict):
            found = (self.host_forwarding[gid], None)
        self._blocks[gid] = found
        return found

    def _cloud_of(self, gid: Any) -> tuple[CloudAdapter, str] | None:
        """The cloud a node stands for (a VPC or VNet, a transit gateway...)."""
        if gid is None or self.forwarding(gid)[0] is not None:
            return None
        for org_ref, node_id, _provider in self.refs_of.get(gid, []):
            adapter = self.clouds.get(org_ref)
            kind = (self.snap_nodes.get((org_ref, node_id)) or {}).get("kind")
            if adapter is not None and kind not in _NOT_CLOUD_HOPS:
                return adapter, node_id
        return None

    def _home_network(self, gid: Any) -> tuple[CloudAdapter, str] | None:
        """The cloud and VPC or VNet snapshot node of a device that is also an
        instance in it (a Meraki vMX, an FTDv, a Cato vSocket)."""
        for org_ref, node_id, _provider in self.refs_of.get(gid, []):
            adapter = self.clouds.get(org_ref)
            if adapter is None or not node_id.startswith(("i:", "vm:")):
                continue
            site = str((self.snap_nodes.get((org_ref, node_id)) or {}).get("site") or "")
            network = self.gateways.get((org_ref, site), "")
            if adapter.network_id(network):
                return adapter, network
        return None

    def _cloud_holding(self, address: Any, near: Any = None) -> tuple[CloudAdapter, str] | None:
        """The cloud that holds ``address``, and the graph node of its VPC or
        VNet. For ``near``, a device, the networks it is in or leads to come
        first (``_own_networks``), by their whole range: one that has the
        address keeps it, with or without a subnet for it. Else the one
        whose collected subnets hold it. A range that several VPCs use
        (every default VPC has the same one) is ambiguous anywhere else,
        whichever of them has a subnet there: none of them is the answer."""
        own = self._own_holding(address, near)
        if own:
            return own[0] if len(own) == 1 else None
        network = net(address if isinstance(address, str) else show(address))
        if network is None or len(self._networks_holding(network)) > 1:
            return None
        found: list[tuple[CloudAdapter, str]] = []
        for adapter in self.clouds.values():
            try:
                place = adapter.locate(address)
            except ValueError:
                continue
            if place["ambiguous"]:
                return None
            if place["subnet"] is not None:
                gid = self.graph_of.get((adapter.org_ref, adapter.network_node(place)))
                if gid is not None:
                    found.append((adapter, gid))
        return found[0] if len(found) == 1 else None

    def _own_holding(self, address: Any, near: Any) -> list[tuple[CloudAdapter, Any]]:
        """Those of the networks the device ``near`` is in or leads to that
        have ``address``: the one it is in alone, when that has it."""
        home = self._home_network(near) if near is not None else None
        if home is not None:
            adapter, node_id = home
            gid = self.graph_of.get((adapter.org_ref, node_id))
            if gid is not None and adapter.covers(address, adapter.network_id(node_id)):
                return [(adapter, gid)]
        return [
            (adapter, gid)
            for gid, (adapter, network, _gateway) in self._linked_networks(near).items()
            if adapter.covers(address, network)
        ]

    def _own_networks(self, gid: Any) -> list[Any]:
        """The VPCs and VNets the device ``gid`` is in or leads to."""
        home = self._home_network(gid)
        inside = self.graph_of.get((home[0].org_ref, home[1])) if home is not None else None
        return list(dict.fromkeys([*([inside] if inside is not None else []), *self._linked_networks(gid)]))

    def _linked_networks(self, gid: Any) -> dict[Any, tuple[CloudAdapter, str, Any]]:
        """The VPCs and VNets the map links the device ``gid`` to, itself or
        through a cloud gateway (the VPN gateway the tunnel of an IPsec site
        ends on): ``{graph node: (cloud, network id, node it enters by)}``."""
        found: dict[Any, tuple[CloudAdapter, str, Any]] = {}
        for near in self.linked.get(gid, []):
            cloud = self._cloud_of(near)
            if cloud is None:
                continue
            for far in [near] if cloud[0].network_id(cloud[1]) else self.linked.get(near, []):
                own = self._cloud_of(far)
                network = own[0].network_id(own[1]) if own is not None else ""
                if own is not None and network and own[0] is cloud[0]:
                    found.setdefault(far, (own[0], network, near))
        return found

    def _network_asked(self, gid: Any, address: Network) -> Any:
        """``gid`` when it is a VPC or VNet that has ``address``: the
        network an end was placed in, which other networks with the same
        range do not stand for. Else ``None``."""
        cloud = self._cloud_of(gid)
        network = cloud[0].network_id(cloud[1]) if cloud is not None else ""
        return gid if cloud is not None and network and cloud[0].covers(address, network) else None

    def _unnamed_here(self, flow: Flow, adapter: CloudAdapter, network: str) -> tuple[Any, str, str] | None:
        """Why a flow to a server asked about by name does not end at that
        server in the VPC or VNet ``network``, which has its address, as
        ``(the network's graph node, status, text)``; ``None`` when nothing
        says so. The name was looked up at a private address and no collected
        service has it, though this cloud's collected services have names of
        its zone (``ServiceIndex.akin``): the address alone led here, and
        another network, one that is not collected, may use it too. Blocked
        when a service with other names holds the address here, else unknown."""
        domain = flow.app.domain if flow.app is not None else ""
        if not domain or flow.dst_unknown or _public(flow.dst) or flow.dst.prefixlen != flow.dst.max_prefixlen:
            return None
        if any(each.services.holding(domain) for each in self.clouds.values()):
            return None
        if not adapter.services.akin(domain) or not adapter.covers(flow.dst, network):
            return None
        reached = self.graph_of.get((adapter.org_ref, adapter.node_of(network)))
        if reached is None:
            return None
        shown, place = show(flow.dst), self._place_names([reached])
        holder = adapter.locate(flow.dst, network).get("service")
        if holder is not None and holder.endpoint_names:
            text = (
                f"Traffic to {shown} reaches {place}, where the address is {holder.label}, not the server asked "
                f"about: {domain} is not one of its names, and no collected service has that name. Another network "
                "that is not collected may use the same address."
            )
            return reached, BLOCKED, text
        text = (
            f"Traffic to {shown} reaches {place}, but no collected service has the name {domain}, though names "
            "of its kind are collected here. Whether the server asked about is there is not known: another "
            "network that is not collected may use the same address."
        )
        return reached, UNKNOWN, text

    def _cato_sites_sharing(self, org_ref: int | None, route: dict, address: Network) -> str:
        """The Cato sites that all have the range of ``route`` and lead to
        different networks, named with the VPC or VNet behind each; ``""``
        when the range is one site's, or every site of it leads to the same
        place. Only a network the map ties to the site counts: where the
        address is elsewhere says nothing about the site."""
        if org_ref is None or (self.snapshots.get(org_ref) or {}).get("provider") != "cato":
            return ""
        prefix = net(route.get("prefix"))
        sites: dict[Any, Any] = {}
        for (ref, _site), node_id in self.gateways.items():
            gid = self.graph_of.get((ref, node_id)) if ref == org_ref else None
            routes = (self.forwarding(gid)[0] or {}).get("routes") or [] if gid is not None else []
            if any(r.get("kind") == "connected" and net(r.get("prefix")) == prefix for r in routes):
                own = self._own_holding(address, gid)
                sites[gid] = own[0][1] if len(own) == 1 else None
        if len(set(sites.values())) < 2:
            return ""
        return ", ".join(
            sorted(
                f"{self.label(gid)} ({self._place_names([network])})" if network is not None else self.label(gid)
                for gid, network in sites.items()
            )
        )

    def label(self, gid: Any) -> str:
        if gid is None:
            return "Internet"
        return str((self.nodes.get(gid) or {}).get("label") or gid)

    def _place_names(self, owners: list[Any]) -> str:
        """The places an address may be at, to choose from: a VPC or VNet
        with its account, as its name alone may be in several accounts."""
        names = {gid: self.label(gid) for gid in owners}
        for entry in self.subnets:
            if entry.get("kind") not in _CLOUD_SUBNET_KINDS or not entry.get("site_name"):
                continue
            gid = self.graph_of.get((int(entry.get("org_ref", 0)), str(entry.get("node_id") or "")))
            if gid in names:
                account, site = str(entry.get("account") or ""), str(entry["site_name"])
                names[gid] = site if not account or site.startswith(f"{account} / ") else f"{account} / {site}"
        return ", ".join(sorted(names.values()))

    def _site(self, gid: Any) -> str:
        node = self.nodes.get(gid) or {}
        ref = node.get("meraki") or {}
        return str(ref.get("site_name") or node.get("group_name") or "")

    def _provider(self, gid: Any) -> str:
        node = self.nodes.get(gid) or {}
        ref = node.get("meraki")
        if isinstance(ref, dict):
            return str(ref.get("provider") or "meraki")
        if isinstance(gid, int) or node.get("in_inventory"):
            return PROVIDER_INVENTORY
        return "unknown"

    def _new_hop(self, gid: Any, edge: Any, ingress: str = "") -> dict:
        if gid is None:
            return hop(None, edge, "Internet", "", "internet", ingress)
        return hop(gid, edge, self.label(gid), self._site(gid), self._provider(gid), ingress)

    # ── Who a flow is from ─────────────────────────────────────────────────

    def _directory(self, org_ref: int) -> identity.Directory:
        """The collected user list of a source."""
        if org_ref not in self._directories:
            listed = (self.snapshots.get(org_ref) or {}).get(_USER_DIRECTORY)
            self._directories[org_ref] = identity.Directory(listed.get("users") if isinstance(listed, dict) else None)
        return self._directories[org_ref]

    def _account(self, org_ref: int) -> str:
        """The name of a source's account."""
        return str(((self.snapshots.get(org_ref) or {}).get("org") or {}).get("name") or org_ref)

    def _account_node(self, gid: Any, org_ref: int) -> dict | None:
        """The node a Cato account's snapshot has for a graph node."""
        for ref, node_id, _provider in self.refs_of.get(gid, []):
            if ref == org_ref:
                return self.snap_nodes.get((ref, node_id))
        return None

    def _connected_user(self, gid: Any) -> tuple[identity.Who, dict] | None:
        """The user whose Cato Client a graph node is, and the node its
        snapshot has for it; ``None`` for any other node."""
        for org_ref, node_id, _provider in self.refs_of.get(gid, []):
            node = self.snap_nodes.get((org_ref, node_id)) or {}
            if node.get("kind") == "user" and (self.snapshots.get(org_ref) or {}).get("provider") == "cato":
                who = self._directory(org_ref).connected(node.get("identity") or _recorded_identity(node))
                return (who, node) if who.known else None
        return None

    def _seen(self, gid: Any, walk: _Walk) -> Flow:
        """The walk's flow as the rule sets of ``gid`` see it. Cato knows
        who a flow is from where it enters the account's network, at the hop
        ahead of its own PoPs and Cloud: a user's Client says which user
        (unless the trace was asked about another) and how the user is
        connected; a Socket or an IPsec site, that the flow comes from a
        site. A flow the user's Split Tunnel sent out of the device directly
        did not come in by the Client, wherever its local address was placed
        (``placed_at``). The replies are from no user."""
        org_ref = self.forwarding(gid)[1]
        if walk.reply or org_ref is None or (self.snapshots.get(org_ref) or {}).get("provider") != "cato":
            return walk.flow
        entry: Any = None
        node: dict | None = None
        for at in reversed(range(len(walk.hops) - 1)):
            if walk.placed_at is not None and at < walk.placed_at:
                entry = node = None
                break
            entry = walk.hops[at]["node"]
            node = self._account_node(entry, org_ref)
            if node is None or node.get("kind") != "cloud":
                break
        one = walk.flow.src.prefixlen == walk.flow.src.max_prefixlen
        # The same one for every flow of that user from there: they keep what the rules decided for them.
        key = (org_ref, walk.flow.user, entry, one)
        if key not in self._entered:
            if len(self._entered) >= _KEPT_WHO:
                self._entered.clear()
            self._entered[key] = self._who_enters(org_ref, walk.flow.user, entry, node, one)
        who = self._entered[key]
        if walk.flow.user and not who.listed and self._directory(org_ref).collected:
            walk.notes.append(
                f"{UNKNOWN_USER_NOTE}Cato {self._account(org_ref)} has the name, e-mail or id typed: "
                "its rules that name users are decided for that text alone."
            )
        return replace(walk.flow, who=who)

    def _who_enters(self, org_ref: int, asked: str, gid: Any, node: dict | None, one: bool) -> identity.Who:
        """Who a flow is from that enters a Cato account at a graph node
        (``node`` in its snapshot, ``None`` when it has none), ``asked``
        about as a user or not, and from ``one`` address or several. Asked
        about by a name several users have, a flow from the device of one of
        them is from that one."""
        who = self._directory(org_ref).asked(asked) if asked else identity.Who()
        if node is None or node.get("kind") == "cloud":
            return who
        if node.get("kind") != "user":
            return replace(who, origin=identity.SITE)
        connected = self._connected_user(gid) if one else None
        if connected is None:
            return who
        own = connected[0]
        if not who.known or (len(who.users) > 1 and any({*own.users[0]} & {*each} for each in who.users)):
            return own
        return replace(own, name=who.name, users=who.users, listed=who.listed)

    # ── Where an end is ────────────────────────────────────────────────────

    def _node_id(self, given: Any) -> Any:
        if isinstance(given, str) and given.lstrip("-").isdigit() and given not in self.nodes:
            return int(given)  # an inventory host's id, as a query string carries it
        return given

    def _locate(self, network: Network, given: Any, home: Any = None) -> dict[str, Any]:
        """Where ``network`` is: on ``given``, the node the caller named,
        else on ``home``, the network of the service whose DNS name was
        typed, else wherever it is collected. A named node that nothing
        collected ties to ``network`` (``_collected_on``) is kept, for a
        note: with ``inside``, the VPC or VNet the node is an instance in
        when that has ``network`` (the device's own network holds it, so
        something collected does place it by the device), else with
        ``unconfirmed``, the other nodes it is collected on."""
        place: dict[str, Any] = {"address": show(network), "node": None, "ambiguous": []}
        given = self._node_id(given)
        if given is not None and given in self.nodes:
            place["node"] = given
            if not self._collected_on(given, network):
                home = self._home_network(given)
                inside = self.graph_of.get((home[0].org_ref, home[1])) if home is not None else None
                if home is not None and inside is not None and home[0].covers(network, home[0].network_id(home[1])):
                    place["inside"] = inside
                else:
                    # Kept where it was picked, and said so: nothing collected agrees.
                    place["unconfirmed"] = [g for g in self._holders(network) if g != given]
            return place
        # A device that was named and is not on the map is not replaced in
        # silence by wherever the address is collected.
        place["missing"] = given is not None
        if home is not None:
            place["node"] = home
            return place
        owners = self._holders(network)
        if len(owners) > 1:
            place["ambiguous"] = owners
        elif owners:
            place["node"] = owners[0]
        return place

    def _connected_users(self, user: str) -> tuple[dict[Any, tuple[Any, dict]], bool, bool]:
        """The connected remote users named ``user`` (an ``apps.user_key``):
        ``(found, listed, unkeyed)``. ``found`` maps the graph node of each
        to ``(org_ref, snapshot node)``; ``listed`` says some source could
        say who is connected, ``unkeyed`` that a Cato source's user nodes
        were collected without ``user_keys`` (see ``_user_start``)."""
        found: dict[Any, tuple[Any, dict]] = {}
        listed = unkeyed = False
        for org_ref, snapshot in self.snapshots.items():
            listed = listed or snapshot.get("provider") == "cato"
            for node in snapshot.get("nodes") or []:
                if not isinstance(node, dict) or node.get("kind") != "user":
                    continue
                keys = node.get("user_keys")
                if not isinstance(keys, list):
                    unkeyed = unkeyed or snapshot.get("provider") == "cato"
                    continue
                listed = True
                gid = self.graph_of.get((org_ref, str(node.get("id") or "")))
                if gid is not None and user in identity.Members(str(k).partition(":")[2] for k in keys):
                    found.setdefault(gid, (org_ref, node))
        return found, listed, unkeyed

    def user_place(self, source_user: str | None) -> tuple[Any, Network, Any] | None:
        """Where the one connected remote user named ``source_user`` is:
        ``(graph node, VPN address, org_ref of its source)``, or ``None``
        when no user is named, none or several are connected under the name,
        or the one has no VPN address. A caller that traces many sources as
        one user (the reachability sweep) asks this to tell which of them
        are that user's (``trace`` ``place_user``)."""
        user = trace_apps.user_key(source_user)
        found = self._connected_users(user)[0] if user else {}
        if len(found) != 1:
            return None
        [(gid, (org_ref, node))] = found.items()
        address = net(node.get("ip"))
        return None if address is None else (gid, address, org_ref)

    def _user_start(
        self, user: str, shown: str, src: Network, sources: set[int] | None = None
    ) -> tuple[Network, Any, str]:
        """Where a trace asked about ``user`` (an ``apps.user_key``; ``shown``
        as typed) starts when it has no source node, or when the node picked
        is the owner of a remote user address pool that holds ``src`` (the
        Cato Cloud; ``sources`` are then that node's sources, and only their
        users count): ``(source, node, note)``.

        The connected remote users are the snapshot nodes of kind ``user``
        that carry ``user_keys`` (the Cato normaliser's ``_identity_keys``:
        id, e-mail and name, each tagged). Exactly one of them named ``user``
        is the node, so its own block (its Split Tunnel routes) is walked;
        ``src`` stays the source when anything collected says it is on that
        node, else the source is the user's VPN address and the note names
        both. Several, or none, give ``(src, None, note)``: the trace goes
        on by address. A source whose user nodes were collected without
        ``user_keys`` (an older snapshot) cannot say who is connected, so
        no user found there adds no note."""
        users, listed, unkeyed = self._connected_users(user)
        found = {gid: node for gid, (org_ref, node) in users.items() if sources is None or org_ref in sources}
        by_address = f"the trace starts where {show(src)} is collected, not at a user."
        if len(found) > 1:
            each = [self.label(g) + (f" ({n['ip']})" if n.get("ip") else "") for g, n in found.items()]
            names = ", ".join(sorted(each))
            return src, None, f"Several connected remote users are named {shown} ({names}): {by_address}"
        if not found:
            if unkeyed or not listed:
                return src, None, ""
            return src, None, f"No connected remote user is named {shown}: {by_address}"
        [(gid, node)] = found.items()
        if self._collected_on(gid, src):
            return src, gid, ""
        address = net(node.get("ip"))
        who = f"{show(src)} is not an address of the connected remote user {self.label(gid)}"
        if address is None or address.version != src.version:
            note = f"{who}, whose VPN address is not one the trace can use: {by_address}"
            return src, None, note
        return address, gid, f"{who}: the trace starts at that user's VPN address, {show(address)}."

    def _split_tunnel_note(self, gid: Any, org_ref: int | None, block: dict, flow: Flow, items: list[dict]) -> None:
        """On the node that carries the account's Split Tunnel policy (the
        Cato Cloud's ``split_tunnel`` list), where a request starts from a
        remote user address pool of that node: an unknown route item naming
        the enabled rules that could send the destination out of the user's
        device directly, so the flow may never enter Cato. A trace from a
        connected user starts at the user's own node, whose routes are its
        rule, and gets no item here. A user named does not decide it when
        the trace still starts here: no connected user, or several, have the
        name (``_user_start``), or the caller kept the source in place.

        A rule could when it routes all to Cato except ranges that overlap
        the destination, routes only ranges that do not hold all of it, has
        destinations that are no address (a "route only" rule whose ranges
        hold the destination sends it to Cato whatever else it names), is a
        file the user uploads, or has an action Plexus does not know. No
        item when no rule could, when the list is empty (the policy is off)
        or absent (not collected: the hop says so)."""
        rules = block.get("split_tunnel")
        if not isinstance(rules, list) or not rules:
            return
        pool = self._user_pool(gid, flow.src)
        if pool is None:
            return
        dst = flow.dst
        could: list[str] = []
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            ranges = [c for c in (net(value) for value in rule.get("cidrs") or []) if c is not None]
            ranges = [c for c in ranges if c.version == dst.version]
            mode = str(rule.get("mode") or "")
            names = bool(rule.get("unresolved"))
            if mode == "except":
                why = "an exception" if any(c.overlaps(dst) for c in ranges) else ""
                why = why or ("exceptions that are not addresses" if names else "")
            elif mode == "only":
                held = any(contains(c, dst) for c in ranges)
                why = "" if held else "selected destinations that are not addresses" if names else "not selected"
            elif mode == "off":
                why = ""
            else:
                why = "a file the user uploads" if mode == "user" else "an action Plexus does not know"
            if why:
                who = str(rule.get("applies_to") or "").strip()
                name = str(rule.get("name") or f"Rule {rule.get('index')}")
                could.append(f"{name} ({f'{who}: ' if who else ''}{why})")
        if not could:
            return
        listed = ", ".join(could[:5]) + (f" and {len(could) - 5} more" if len(could) > 5 else "")
        source = (
            "is a remote user address pool" if flow.src == pool else f"is in the remote user address pool {show(pool)}"
        )
        if flow.user:
            why = f"the trace is not from the device of one connected remote user named {flow.user_shown}"
            decide = "the user's device: it is decided when exactly one connected remote user has that name."
        else:
            why, decide = "no user is named", "the user: name the user to decide it."
        text = (
            f"{show(flow.src)} {source} and {why}, so the trace "
            f"starts at {self.label(gid)} as if the flow were sent to Cato. A Split Tunnel rule could send "
            f"{_dst_text(flow)} out of the user's device directly instead: {listed}. Which rule applies depends on "
            f"{decide}"
        )
        items.append(item(ROUTE, UNKNOWN, "Split Tunnel policy", text))

    def _user_pool(self, gid: Any, src: Network) -> Network | None:
        """The remote user address pool of the node ``gid`` that holds
        ``src``, if one does."""
        for entry in self.subnets:
            cidr = net(entry.get("cidr"))
            if entry.get("kind") != "pool" or cidr is None or not contains(cidr, src):
                continue
            if self.graph_of.get((int(entry.get("org_ref", 0)), str(entry.get("node_id") or ""))) == gid:
                return cidr
        return None

    def _from_remote_user(self, gid: Any, walk: _Walk) -> bool:
        """Whether the walk is the request of a flow a remote user sends: a
        user is named, the walk starts at a remote user's node, or the
        source is in a remote user address pool of the node ``gid``."""
        if walk.reply:
            return False
        first = self.nodes.get(walk.hops[0]["node"]) if walk.hops else None
        if walk.flow.user or (isinstance(first, dict) and first.get("kind") == "user"):
            return True
        return self._user_pool(gid, walk.flow.src) is not None

    def _collected_on(self, gid: Any, network: Network) -> bool:
        """Whether anything collected says ``network`` is on the node
        ``gid``: a subnet row of it, the range or a subnet of the VPC or VNet
        it is, the node's own address, an interface address or range, a
        connected route, or a NAT that answers on the address."""
        if self._network_asked(gid, network) is not None:
            return True
        for entry in self.subnets:
            cidr = net(entry.get("cidr"))
            if cidr is None or not contains(cidr, network):
                continue
            if self.graph_of.get((int(entry.get("org_ref", 0)), str(entry.get("node_id") or ""))) == gid:
                return True
        if network.prefixlen == network.max_prefixlen:
            # The node's own address counts for any node: ``ip_owner`` has it
            # only for an inventory host, and the page picks a vendor device,
            # VPN peer or neighbor by that address too.
            own = net((self.nodes.get(gid) or {}).get("ip"))
            if own == network or gid in self.ip_owner.get(show(network), []):
                return True
        block = self.forwarding(gid)[0] or {}
        ranges = [i.get("cidr") for i in block.get("interfaces") or [] if isinstance(i, dict)]
        ranges += [r.get("prefix") for r in block.get("routes") or [] if r.get("kind") == "connected"]
        for value in ranges:
            cidr = net(value)
            if cidr is not None and contains(cidr, network):
                return True
        return any(g == gid and contains(public, network) for public, g in self.nat_owner)

    def _holders(self, network: Network) -> list[Any]:
        """The devices whose collected subnets hold ``network`` (the longest
        prefix wins; on a tie a device that holds it beats one that only
        has a static route to it, as a GlobalProtect pool's gateway beats
        the branch that routes the pool to it), else, for an address, those
        that answer on it.

        Cloud networks (a VPC or VNet) are not ranked against one another:
        each has an address space of its own, so a collected host in one
        says nothing about the same address in another. When one of them
        wins, every other that holds ``network`` is a holder too, after the
        winners. A cloud host still beats the range a Cato or Meraki site or
        a static route declares."""
        owners: list[Any] = []
        routed: dict[Any, bool] = {}
        longest = -1
        clouds: dict[Any, int] = {}  # cloud network -> its longest prefix that holds ``network``
        for entry in self.subnets:
            cidr = net(entry.get("cidr"))
            if cidr is None or not contains(cidr, network):
                continue
            gid = self.graph_of.get((int(entry.get("org_ref", 0)), str(entry.get("node_id") or "")))
            if gid is None:
                continue
            if entry.get("kind") in _CLOUD_SUBNET_KINDS:
                clouds[gid] = max(clouds.get(gid, -1), cidr.prefixlen)
            if cidr.prefixlen < longest:
                continue
            if cidr.prefixlen > longest:
                owners, routed, longest = [], {}, cidr.prefixlen
            if gid not in owners:
                owners.append(gid)
            routed[gid] = routed.get(gid, True) and entry.get("kind") == "static"
        if any(routed.values()) and not all(routed.values()):
            owners = [g for g in owners if not routed[g]]
        if longest in clouds.values():
            owners += [g for g in clouds if g not in owners]
        if not owners and network.prefixlen == network.max_prefixlen:
            owners = list(self.ip_owner.get(show(network), []))
            if not owners:
                owners = list(dict.fromkeys(g for public, g in self.nat_owner if contains(public, network)))
        return owners

    def _same_place(self, reached: Any, walk: _Walk, on: str = "") -> bool:
        """Whether a flow delivered at ``reached``, on its interface ``on``
        when known, is at the end asked about, ``walk.dest``: that node, a
        device of the same site (the spare of a warm-spare pair, the switch
        behind the appliance), a linked device on the same LAN
        (``_on_one_lan``), or the VPC or VNet the device is an instance in.
        An end that is nowhere on the map, and one that is a cloud network or
        service (``_network_asked`` compares those), is not compared."""
        dest = walk.dest
        if dest is None or reached is None or reached == dest or self._cloud_of(dest) is not None:
            return True
        home = self._home_network(dest)
        if home is not None and self.graph_of.get((home[0].org_ref, home[1])) == reached:
            return True
        if self._cloud_of(reached) is not None:
            return False
        if self._sites_of(reached) & self._sites_of(dest):
            return True
        passed = any(h["node"] == dest for h in walk.hops)
        return self._on_one_lan(reached, dest, on, walk.flow.dst, passed)

    def _on_one_lan(self, reached: Any, dest: Any, on: str, network: Network, passed: bool = False) -> bool:
        """Whether a link on the map puts ``dest`` on the LAN ``reached``
        delivers ``network`` on. A link alone does not: a transit or WAN link
        joins routers that each have a LAN of their own. The link's ports
        decide when either is an interface with an address (``_port_holds``).
        When neither is (a switch port, a port not collected), devices of two
        known sites are apart; a device with no site shares the LAN, except
        an end asked about that has the range on an interface of its own
        while the delivering device has a site, or is in another inventory
        group (``_groups_apart``). Of two groups, an end that routed the flow
        on itself (``passed``) is apart as well. The members of a stack or an
        HA pair are one place."""
        silent = False
        for edge in self.between.get(_pair(reached, dest), []):
            protocol = str(edge.get("protocol") or "")
            if protocol.startswith("vpn"):
                continue
            if protocol == "stack":
                return True
            near, far = str(edge.get("source_interface") or ""), str(edge.get("target_interface") or "")
            if edge.get("from") != reached:
                near, far = far, near
            ends = (self._port_holds(reached, near, network, on), self._port_holds(dest, far, network))
            known = [holds for holds in ends if holds is not None]
            if known and all(known):
                return True
            silent = silent or not known
        if not silent:
            return False
        grouped = self._groups_apart(reached, dest)
        if not self._sites_of(reached) and not grouped:
            return True
        if self._sites_apart(reached, dest) or (grouped and passed):
            return False
        # A site is not known for both. With the address itself, or with
        # no copy of the range, it is no second network that uses the range.
        has_it = dest in self.ip_owner.get(show(network), []) or net(self.nodes[dest].get("ip")) == network
        return has_it or not self._collected_on(dest, network)

    def _port_holds(self, gid: Any, port: str, network: Network, on: str = "") -> bool | None:
        """Whether the link port ``port`` of the device ``gid`` is on the LAN
        that holds ``network``: the port, a subinterface of it or a further
        address of either (``of``) is the interface ``on``, or has the
        network in its range when ``on`` is not known. ``None`` when the port
        is no interface with an address."""
        key = interface_key(port)
        if not key:
            return None
        rows = [
            i
            for i in (self.forwarding(gid)[0] or {}).get("interfaces") or []
            if (i.get("ip") or i.get("cidr"))
            and f"{interface_key(i.get('of') or i.get('name') or '')}.".startswith(f"{key}.")
        ]
        if not rows:
            return None
        if on:
            return any(i.get("name") == on for i in rows)
        ranges = [net(i.get("cidr")) for i in rows]
        return any(cidr is not None and contains(cidr, network) for cidr in ranges)

    def _sites_of(self, gid: Any) -> set[tuple[int, str]]:
        """The sites of the sources a device is collected from."""
        found = set()
        for org_ref, node_id, _provider in self.refs_of.get(gid, []):
            site = str((self.snap_nodes.get((org_ref, node_id)) or {}).get("site") or "")
            if site:
                found.add((org_ref, site))
        return found

    def _sites_apart(self, a: Any, b: Any) -> bool:
        """Whether the sites of both devices are known and none is shared."""
        ours, theirs = self._sites_of(a), self._sites_of(b)
        return bool(ours and theirs) and not ours & theirs

    def _groups_apart(self, a: Any, b: Any) -> bool:
        """Whether two inventory hosts are in different inventory groups. A
        group stands for the site a host does not have, but says less: it may
        be a role (core, access) within one place, so it is weighed with what
        else is collected (``_on_one_lan``)."""
        ours, theirs = ((self.nodes.get(gid) or {}).get("group_id") for gid in (a, b))
        return ours is not None and theirs is not None and ours != theirs

    def _elsewhere(self, walk: _Walk, reached: Any, on: str = "") -> dict | None:
        """The item that ends a flow delivered at ``reached`` (on its
        interface ``on``, when known), which is not the end asked about
        (``_same_place``): the address is in use in both places, and the
        routes lead to this one. A VPC or VNet has an address space of its
        own, so the end asked about is not reached; whether a device's
        network is the one asked about, on a device this path does not pass,
        is not known. ``None`` when it is the end, and
        when the end asked about routed the flow on itself
        (``_routed_on_note``)."""
        if self._same_place(reached, walk, on):
            return None
        dest = walk.dest
        asked = self._with_site(dest)
        what = "replies" if walk.reply else "traffic"
        end = "source" if walk.reply else "destination"
        shown = show(walk.flow.dst)
        if any(h["node"] == dest for h in walk.hops):
            return None
        if self._cloud_of(reached) is not None:
            text = (
                f"Several networks use this address range: {what} to {shown} reach{'' if walk.reply else 'es'} "
                f"{self._place_names([reached])}, not {asked}, the {end} asked about."
            )
            return item(ROUTE, BLOCKED, end.capitalize(), text)
        text = (
            f"The {what} to {shown} {'are' if walk.reply else 'is'} delivered at {self.label(reached)}, but the "
            f"{end} asked about is on {asked}, which this path does not pass. Both use this address range: "
            "whether they are the same network is not known."
        )
        return item(ROUTE, UNKNOWN, end.capitalize(), text)

    def _routed_on_note(self, walk: _Walk, reached: Any, on: str = "") -> None:
        """Notes that the end asked about routed the flow on to ``reached``, a
        device of another site or inventory group, which delivers it (on its
        interface ``on``).
        Only for a flow that is delivered: called after the last rules."""
        dest = walk.dest
        if self._same_place(reached, walk, on) or not any(h["node"] == dest for h in walk.hops):
            return
        if not self._sites_apart(reached, dest) and not self._groups_apart(reached, dest):
            return
        what, end = ("replies", "source") if walk.reply else ("traffic", "destination")
        walk.notes.append(
            f"The {what} to {show(walk.flow.dst)} {'pass' if walk.reply else 'passes'} {self._with_site(dest)}, "
            f"the {end} asked about, which routes {'them' if walk.reply else 'it'} on: "
            f"{'they are' if walk.reply else 'it is'} delivered at {self._with_site(reached)}."
        )

    def _with_site(self, gid: Any) -> str:
        """A device as a sentence names it, with its site when that says more."""
        label, site = self.label(gid), self._site(gid)
        return f"{label} ({site})" if site and site != label else label

    def _first_owner(self, owners: list[Any]) -> Any:
        """The owner of an address the flow goes to: the device that stands
        for its site (the primary of a warm-spare pair, whose spare owns the
        same VLAN addresses but holds no tunnel) ahead of the others."""
        return next((g for g in owners if g in self.site_devices), owners[0])

    def _end(self, place: dict) -> dict[str, Any]:
        gid = place["node"]
        return {
            "address": place["address"],
            "node": gid,
            "label": self.label(gid) if gid is not None else "",
            "site": self._site(gid) if gid is not None else "",
        }

    # ── The trace ──────────────────────────────────────────────────────────

    def app_target(self, text: Any) -> trace_apps.Target:
        """What the application or domain ``text`` is, from the catalogs of
        the snapshots (``apps.target``); raises ``ValueError`` for an empty
        or too long text."""
        if self._app_catalog is None:
            self._app_catalog = trace_apps.catalog_of(self.snapshots.values())
        return trace_apps.target(text, self._app_catalog)

    def _service_name(self, text: Any, given: Any = None) -> tuple[str, str, Any, str]:
        """``text`` as an address: a DNS name a cloud collector reported for
        a managed service (``services.ServiceIndex.named``) becomes an
        address it stands for, with a note saying so, and the graph node of
        that service's VPC or VNet, as other networks may use the address
        too. ``given``, the node the caller named for the end, chooses among
        the networks of a name several of them use; without one the last
        value says so and asks which. Anything else is returned as it is."""
        raw = str(text or "").strip()
        if not raw or net(raw) is not None:
            return raw, "", None, ""
        found = [
            (self.graph_of.get((adapter.org_ref, adapter.node_of(service.network))), service, address)
            for adapter in self.clouds.values()
            for service, address in adapter.services.named(raw)
        ]
        if not found:
            return raw, "", None, ""
        given = self._node_id(given)
        if given in self.nodes:
            found = [hit for hit in found if hit[0] == given] or found
        home, service, address = next((hit for hit in found if hit[0] is not None), found[0])
        homes = {gid: f"{self.label(gid)} ({a})" for gid, _s, a in reversed(found) if gid is not None}
        if len(homes) > 1 and given not in self.nodes:
            where = ", ".join(sorted(homes.values()))
            question = (
                f"{raw} is the DNS name of services in several networks: {where}. "
                "Which do you mean? Pick the subnet of that one."
            )
            return address, "", None, question
        others = sorted({a for _g, _s, a in found if a != address})
        also = f" It also stands for {', '.join(others)}." if others else ""
        note = f"{raw} is the DNS name of {service.label}: traced to {address}, as collected.{also}"
        # A public address is one network's alone: it is placed as a typed one is.
        return address, note, None if address in service.public else home, ""

    def _service_ports(self, address: Network, gid: Any, domain: str = "") -> list[str]:
        """The single ports the managed service at ``address`` on the graph
        node ``gid`` is known to take (``services.single_ports``), ``[]`` when
        there is no such service. ``domain`` is the server's name that was
        looked up at ``address``: it finds a service collected without one."""
        if address.prefixlen != address.max_prefixlen:
            return []
        for adapter in self.clouds.values():
            frontend = adapter.services.frontends.get(show(address))
            if frontend is not None:
                return managed_services.single_ports(frontend, public=True)
        named = [(adapter, s) for adapter in self.clouds.values() for s in adapter.services.holding(domain)]
        if _public(address):
            return managed_services.single_ports(named[0][1], public=True) if len(named) == 1 else []
        cloud = self._cloud_of(gid)
        network = cloud[0].network_id(cloud[1]) if cloud else ""
        if cloud is None or not network:
            return []
        service = cloud[0].locate(address, network).get("service") or next(
            (s for adapter, s in named if adapter is cloud[0] and s.network == network), None
        )
        return managed_services.single_ports(service) if service is not None else []

    def _interface_networks(self, address: Network) -> dict[Any, str]:
        """Graph node of each VPC with a collected network interface at the
        private ``address`` -> what that interface is (``CloudAdapter.interfaces_at``)."""
        found: dict[Any, str] = {}
        for adapter in self.clouds.values():
            for network, text in adapter.interfaces_at(address):
                gid = self.graph_of.get((adapter.org_ref, adapter.node_of(network)))
                if gid is not None:
                    found.setdefault(gid, text)
        return found

    def _looked_up_name(self, domain: str, address: Network, given: Any = None) -> tuple[bool, str, Any, str]:
        """What the address ``domain`` was looked up at says about it, as
        ``(server, note, home, question)``. ``server``: it is a server's name,
        not an internet application, as a collected cloud service has it or
        the address is private. ``home`` is the graph node of that service's
        VPC or VNet for a private address; ``question`` asks which when
        services in several networks have the name and ``given``, the node
        the caller named, is none of them.

        A private address no collected service's name gives is placed by the
        network interfaces collected at it (AWS): every address in use in a
        VPC is an interface's, so the VPC with one there is where the server
        is, whatever service it is; with several, ``question`` asks which."""
        found = [
            (self.graph_of.get((adapter.org_ref, adapter.node_of(service.network))), service)
            for adapter in self.clouds.values()
            for service in adapter.services.holding(domain)
        ]
        shown = show(address)
        if not found:
            if _public(address):
                return False, "", None, ""
            if self._node_id(given) not in self.nodes:
                held = self._interface_networks(address)
                if len(held) == 1:
                    ((home, interface),) = held.items()
                    note = (
                        f"{domain} gives the private address {shown}, which network interface {interface} has in "
                        f"{self._place_names([home])}: traced there."
                    )
                    return True, note, home, ""
                if held:
                    places = sorted((self._place_names([gid]), text) for gid, text in held.items())
                    where = "; ".join(f"{text} in {place}" for place, text in places)
                    question = (
                        f"{domain} gives the private address {shown}, which a network interface has in each of "
                        f"several networks: {where}. No collected service has the name {domain}, so which of "
                        "them the server is in is not known. Pick the subnet of the one you mean."
                    )
                    return True, "", None, question
            note = f"{domain} gives the private address {shown}, so it is not taken for an internet application."
            # No collected service has the name, so nothing says which of the
            # networks with this range the server is in: one of them having a
            # subnet for the address does not make the server its own.
            sharing = self._networks_holding(address)
            if len(sharing) > 1 and self._node_id(given) not in self.nodes and len(self._holders(address)) < 2:
                question = (
                    f"{note} {shown} is in the range of several networks ({self._place_names(list(sharing))}), and no "
                    f"collected service has the name {domain}, so which of them the server is in is not known. "
                    "Pick the subnet of the one you mean."
                )
                return True, "", None, question
            return True, note, None, ""
        given = self._node_id(given)
        if given in self.nodes:
            found = [hit for hit in found if hit[0] == given] or found
        home, service = next((hit for hit in found if hit[0] is not None), found[0])
        homes = {gid: self.label(gid) for gid, _s in found if gid is not None}
        if len(homes) > 1 and given not in self.nodes:
            question = (
                f"{domain} is the DNS name of services in several networks: {', '.join(sorted(homes.values()))}. "
                "Which do you mean? Pick the subnet of that one."
            )
            return True, "", None, question
        note = f"{domain} is the DNS name of {service.label}: traced to {shown}, as looked up."
        known = [*service.private, *service.public]
        if _public(address) and known and shown not in known:
            note = (
                f"{domain} is a name set on {service.label}, but DNS gives {shown}, "
                "which is not one of its addresses: traced there, as looked up."
            )
        # A public address is one network's alone: it is placed as a typed one is.
        return True, note, None if _public(address) else home, ""

    def trace(
        self,
        source: str,
        destination: str,
        *,
        source_node: Any = None,
        destination_node: Any = None,
        protocol: str = "",
        port: int | None = None,
        destination_app: str | None = None,
        source_user: str | None = None,
        place_user: bool = True,
    ) -> dict[str, Any]:
        """Trace ``protocol``/``port`` from ``source`` to ``destination``
        (addresses or networks) and the replies. ``protocol`` ``""`` asks
        about any traffic.

        ``source_user`` names the user the flow is from (a name or an
        e-mail, ``apps.user_key``): rules whose source names users or users
        groups (Cato's) are decided for that user rather than by the
        addresses those users hold now, and a rule's user field (Panorama's
        ``source-user``) beside its addresses (``_source``); the result says
        who was asked about (``source_user``). The replies are not decided
        by user. With no source node, or with the owner of a remote user
        address pool that holds the source picked (the Cato Cloud, which
        holds no user's Split Tunnel routes), the trace starts at that
        user's node when one is connected (``_user_start``; for a picked
        owner, one of that owner's sources). Any other picked node is never
        replaced. ``place_user`` false leaves the source where it is
        collected, for a source that is not that user's, and the user still
        decides the rules.

        With ``None`` or ``""``, a flow that starts at the node of a user
        connected to Cato, where the user's VPN address is collected, is that
        user's to Cato's rules (``_connected_user``): ``source_user`` then
        names them and ``source_user_from`` is ``connection``. Any other flow
        is from no user in particular, one from that address with another
        node picked for it (the Cato Cloud, for its pool) included.

        ``destination_app`` names what the flow is for, an application or a
        domain (``pathtrace.apps``): rules that name applications,
        categories or domains are decided against it, and the result says
        what it was taken for (``destination_app``). ``destination`` is then
        the address it was found at, or ``""`` when none was: the flow goes
        to an internet address that is not known (``Flow.dst_unknown``), so
        a rule that names destination addresses may match it in part, and
        the replies are not traced. A domain that a collected cloud service
        has, or that was found at a private address, is a server's name
        (``_looked_up_name``): the result then carries ``destination_name``
        in place of ``destination_app``.

        Asked about any traffic to a managed service with known ports, the
        result's ``destination`` lists them (``service_ports``), for the
        caller to offer a trace of one."""
        protocol = str(protocol or "").strip().lower()
        protocol = "" if protocol in ("any", "all") else protocol
        if protocol and protocol not in PROTOCOLS:
            raise ValueError(f"protocol must be one of {', '.join(PROTOCOLS)}")
        app = self.app_target(destination_app) if destination_app is not None else None
        unknown = ""
        source, named_source, source_home, which_source = self._service_name(source, source_node)
        destination, named_destination, destination_home, which_destination = self._service_name(
            destination, destination_node
        )
        src, dst = net(source), net(destination)
        if app is not None and not str(destination or "").strip() and src is not None:
            dst = ipaddress.ip_network("::/0" if src.version == 6 else "0.0.0.0/0")
            how = f"{app.domain} could not be looked up" if app.domain else "no domain is known for it"
            unknown = f"The address of {app.name} is not known: {how}"
        for raw, parsed in ((source, src), (destination, dst)):
            if parsed is None:
                raise ValueError(f"{raw!r} is not an IP address or network")
        assert src is not None and dst is not None
        if src.version != dst.version:
            raise ValueError("source and destination must both be IPv4 or both be IPv6")
        ports = (port, port) if port is not None and protocol in ("tcp", "udp") else None
        ephemeral = EPHEMERAL_PORTS if protocol in ("tcp", "udp") else None
        user = trace_apps.user_key(source_user)
        shown = str(source_user).strip() if user else ""
        user_note = ""
        if user and place_user and source_home is None:
            if source_node is None:
                src, source_node, user_note = self._user_start(user, shown, src)
            elif self._user_pool(source_node, src) is not None:
                # The pool's owner was picked: the page always sends it for a pool.
                sources = {org_ref for org_ref, _node_id, _provider in self.refs_of.get(source_node, [])}
                at, node, user_note = self._user_start(user, shown, src, sources)
                if node is not None:
                    src, source_node = at, node
        flow = Flow(src, dst, protocol, ephemeral, ports, app=app, dst_unknown=unknown, user=user, user_shown=shown)

        # A name that was looked up may be a server's own, not an internet
        # application's: rules still read the name, the result does not call it one.
        server, looked_up = False, ""
        if app is not None and not unknown and trace_apps.host(destination_app):
            server, looked_up, home, question = self._looked_up_name(app.domain, dst, destination_node)
            destination_home = destination_home or home
            which_destination = which_destination or question

        start = self._locate(src, source_node, source_home)
        if app is not None and unknown:
            # Nowhere on the map, unless the page names the node it is for.
            end: dict[str, Any] = {"address": app.name, "node": None, "ambiguous": []}
            if destination_node is not None:
                end["node"] = self._locate(dst, destination_node)["node"]
        else:
            end = self._locate(dst, destination_node, destination_home)
        result: dict[str, Any] = {
            "applies": True,
            "traffic": "any traffic" if not protocol else protocol + (f"/{port}" if ports else ""),
            "source": self._end(start),
            "destination": self._end(end),
            "verdict": UNKNOWN,
            "summary": "",
            "asymmetric": {"status": "unknown", "text": "Not traced."},
            "request": {"verdict": UNKNOWN, "summary": "Not traced.", "hops": [], "ports": None},
            "reply": {"verdict": UNKNOWN, "summary": "Not traced.", "hops": [], "ports": None},
            "ports": None,
            "notes": [n for n in (named_source, user_note, named_destination, looked_up) if n],
        }
        if server:
            assert app is not None
            result["destination_name"] = {"name": app.name, "address": show(dst)}
        elif app is not None:
            result["destination_app"] = app.summary(None if unknown else show(dst))
        if user:
            result["source_user"] = shown
        elif src.prefixlen == src.max_prefixlen:
            self._say_connected_user(start, result)
        which = which_source or which_destination
        if which:
            result["summary"] = which
            return result
        for place, side in ((start, "source"), (end, "destination")):
            if place.get("missing") and place["node"] is not None:
                result["notes"].append(
                    f"The device picked for the {side} is not on the map: {place['address']} was placed on "
                    f"{self.label(place['node'])}, where it is collected."
                )
            if "inside" in place:
                home = self.label(place["inside"])
                result["notes"].append(
                    f"{place['address']} is not an address of {self.label(place['node'])} itself: it is in {home}, "
                    f"the network that device is an instance in. It was placed on the device because that was picked "
                    f"for the {side}. Pick {home} to place it in the network instead."
                )
            if "unconfirmed" in place:
                where = self._place_names(place["unconfirmed"])
                collected = f"It is collected on {where}." if where else "It is not collected anywhere."
                result["notes"].append(
                    f"Nothing collected says {place['address']} is on {self.label(place['node'])}: it was placed "
                    f"there only because that was picked for the {side}. {collected}"
                )
        for place in (start, end):
            if place["ambiguous"]:
                where = self._place_names(place["ambiguous"])
                result["summary"] = (
                    f"{place['address']} is in several places ({where}). Pick the subnet of the one you mean."
                )
                return result
        if start["node"] is None and end["node"] is None:
            result["applies"] = False
            result["summary"] = "Neither address is in a collected subnet or on a device of the map."
            if looked_up:
                # A result that does not apply shows its summary alone.
                result["summary"] += f" {looked_up}"
            return result
        if start["node"] is None and not _public(src):
            result["summary"] = f"{start['address']} is not in a collected subnet, so the trace has no place to start."
            return result
        if not protocol and not unknown:
            service_ports = self._service_ports(dst, end["node"], app.domain if app is not None and server else "")
            if service_ports:
                result["destination"]["service_ports"] = service_ports

        request, request_paths, result["request"] = self._follow(
            _Arrival(node=start["node"], first=True), flow, reply=False, dest=end["node"], sessions={}, passed=set()
        )
        if request.delivered and (request.source_unknown or unknown):
            reply: _Walk | None = None
            if request.source_unknown:
                why = _sentence_item(request.source_text.rstrip(".")) or "the device's local address is not collected"
                text = f"{why}, so where the replies go is not known."
            else:
                text = f"{_sentence_item(unknown)}, so where the replies come from is not known."
            if request.sdwan_breakout:
                result["reply"]["summary"] = f"Could not be decided: {text}"
                if request.asked is not None:
                    result["reply"]["ports"] = port_sets.to_json(port_sets.uniform(UNKNOWN, request.asked))
            else:
                result["reply"]["summary"] = f"Not traced: {text}"
            result["asymmetric"] = {"status": "unknown", "text": f"The replies were not traced: {text}"}
        elif request.delivered:
            back = Flow(request.flow.dst, request.flow.src, protocol, request.flow.dst_ports, ephemeral)
            reply, reply_paths, result["reply"] = self._follow(
                _Arrival(node=request.hops[-1]["node"], first=True),
                back,
                reply=True,
                # Replies to an address placed on a device's local network
                # end at the device that holds that network.
                dest=start["node"] if request.placed_node is None else request.placed_node,
                sessions=request.sessions,
                passed={h["node"] for h in request.hops},
                prefer=[h["node"] for h in reversed(request.hops)],
            )
            result["asymmetric"] = self._asymmetry(request, reply)
            self._equal_cost_asymmetry(result["asymmetric"], request_paths, reply_paths)
        else:
            reply = None
            result["reply"]["summary"] = "Not traced: the request does not reach the destination."
            result["asymmetric"] = {
                "status": "unknown",
                "text": "The request does not reach the destination, so the replies were not traced.",
            }

        result["notes"] = list(dict.fromkeys(result["notes"] + request.notes + (reply.notes if reply else [])))
        forward, backward = result["request"], result["reply"]
        if forward["ports"] is not None and request.asked is not None:
            # Read back over the request's ports: a destination NAT may have
            # changed the one port the replies come from.
            both = port_sets.from_json(forward["ports"], request.asked)
            if backward["ports"] is not None:
                both = port_sets.combine(both, port_sets.from_json(backward["ports"], request.asked))
            result["ports"] = port_sets.to_json(both)
        request_only = reply is None and not request.sdwan_breakout
        if request_only or _VERDICT_RANK[forward["verdict"]] >= _VERDICT_RANK[backward["verdict"]]:
            result["verdict"], result["summary"] = forward["verdict"], forward["summary"]
        else:
            result["verdict"], result["summary"] = backward["verdict"], f"Replies: {backward['summary']}"
        return result

    def _say_connected_user(self, start: dict[str, Any], result: dict[str, Any]) -> None:
        """Say in the result which connected user the source is, when it is
        one and the trace was not asked about another (``_seen``)."""
        connected = self._connected_user(start["node"])
        if connected is None:
            return
        who, node = connected
        result["source_user"], result["source_user_from"] = who.name, "connection"
        now = net(node.get("ip"))
        if now is not None and show(now) != start["address"]:
            # Says more than that nothing collected ties the address to them.
            start.pop("unconfirmed", None)
            result["notes"].append(
                f"{who.name} was connected with the address {show(now)} when Cato was last collected, not "
                f"{start['address']}: rules that name addresses are decided for {start['address']}."
            )

    def _direction(self, walk: _Walk) -> dict[str, Any]:
        for each in walk.hops:
            each["status"] = worst([i["status"] for i in each["items"]])
        verdict, at, lead = verdict_of(walk.hops)
        if lead is not None and at is not None:
            where = f"{at['label']}, {lead['where']}" if lead["where"] else at["label"]
            if verdict == BLOCKED and lead["stage"] in (ROUTE, LINK):
                # Nothing denies the flow: no route carries it, or the link it
                # needs is down. A different finding from a rule that blocks it.
                verdict = UNREACHABLE
                summary = f"No path at {where}: {lead['text']}"
            elif verdict == BLOCKED:
                summary = f"Blocked at {where}: {lead['text']}"
            elif verdict == UNKNOWN:
                summary = f"Could not be decided at {where}: {lead['text']}"
            else:
                summary = f"Allowed in part. {where}: {lead['text']}"
        elif not walk.delivered:
            verdict, summary = UNKNOWN, "The walk ended before the destination."
        else:
            path = " → ".join(h["label"] for h in walk.hops)
            summary = f"Every hop allows it: {path}."
        if walk.not_checked:
            names = list(dict.fromkeys(walk.not_checked))
            summary += " Not checked: " + ", ".join([names[0], *(_sentence_item(n) for n in names[1:])]) + "."
        return {"verdict": verdict, "summary": summary, "hops": walk.hops, "ports": self._direction_ports(walk)}

    def _follow(
        self,
        start: _Arrival,
        flow: Flow,
        *,
        reply: bool,
        dest: Any,
        sessions: dict,
        passed: set,
        prefer: list | None = None,
    ) -> tuple[_Walk, list[_Walk], dict[str, Any]]:
        """Walk a direction over every equal-cost route it meets: ``(the walk
        shown, every walk, the direction)``. Every combination of routes is a
        path of its own, since a device can decide by the interface a flow
        comes in on and the one it leaves by: the choices form a tree, and
        each walk adds the branches it passed by. Up to ``MAX_PATHS`` are
        walked, those that take a route no walk took first; the branches
        left are counted. Shown is the walk with the best verdict, then one that reaches the destination,
        then one that passes the devices ``prefer`` (the request's, for the
        replies), then the first found."""

        def walk(picks: dict[tuple, int]) -> _Walk:
            own = {gid: list(entries) for gid, entries in sessions.items()}
            return self._walk(start, flow, reply=reply, dest=dest, sessions=own, passed=passed, picks=picks)

        walks: list[_Walk] = []
        taken: set[tuple[tuple, int]] = set()
        # The picks of each path to walk, with the last one made.
        pending: list[tuple[dict[tuple, int], tuple[tuple, int] | None]] = [({}, None)]
        while pending and len(walks) < MAX_PATHS:
            fresh = next((n for n, (_picks, last) in enumerate(pending) if last not in taken), 0)
            picks, _last = pending.pop(fresh)
            each = walk(picks)
            walks.append(each)
            made = dict(picks)
            for choice in each.choices:
                taken.add((choice.key, choice.taken))
                if choice.key not in made:
                    # Met for the first time, so its first route was taken.
                    pending += [({**made, choice.key: n}, (choice.key, n)) for n in range(1, len(choice.routes))]
                    made[choice.key] = choice.taken
        skipped = len(pending)
        if skipped:
            for each in walks:
                each.skipped_paths = skipped
        directions = [self._direction(each) for each in walks]
        if len(walks) == 1:
            return walks[0], walks, directions[0]

        def order(index: int) -> tuple:
            nodes = [h["node"] for h in walks[index].hops]
            rank = _VERDICT_RANK[directions[index]["verdict"]]
            return (rank, not walks[index].delivered, prefer is not None and nodes != prefer, index)

        best = min(range(len(walks)), key=order)
        shown = walks[best]
        for choice in shown.choices:
            self._word_choice(choice, shown, walks, directions, directions[best]["verdict"], skipped)
        ports = [directions[i]["ports"] for i in range(len(walks))]
        direction = self._direction(shown)
        asked = shown.asked
        if asked is not None and all(p is not None for p in ports):
            sets = [port_sets.from_json(p, asked) for p in ports if p is not None]
            if skipped:
                sets.append(port_sets.uniform(UNKNOWN, asked))
            direction["ports"] = port_sets.to_json(port_sets.across(sets))
        found = _verdict_counts([d["verdict"] for d in directions])
        direction["summary"] += f" Equal-cost paths followed: {len(walks)} ({found})."
        if skipped:
            direction["summary"] += f" At least {skipped} more {'was' if skipped == 1 else 'were'} not followed."
        direction["paths"] = [
            {"label": self._path_label(walks[i]), **{k: directions[i][k] for k in ("verdict", "summary", "hops")}}
            for i in range(len(walks))
            if i != best
        ]
        return shown, walks, direction

    def _path_label(self, walk: _Walk) -> str:
        """``core-sw1 via 10.0.0.4 on Vlan20``: the routes a path takes at its
        choices."""
        return ", ".join(f"{self.label(c.key[0])} {_way(c.routes[c.taken])}" for c in walk.choices)

    @staticmethod
    def _word_choice(
        choice: _Choice, shown: _Walk, walks: list[_Walk], directions: list[dict], verdict: str, skipped: int
    ) -> None:
        """The item of a choice on the path shown: each equal-cost route with
        the worst verdict of the paths that take it. A route that does worse
        than the path shown makes the item partial, one that is not decided
        or was not followed unknown."""
        parts, worse, undecided = [], False, bool(skipped)
        for index, route in enumerate(choice.routes):
            if index == choice.taken:
                parts.append(f"{_way(route)} (the path shown)")
                continue
            found = [
                directions[n]["verdict"]
                for n, walk in enumerate(walks)
                if walk is not shown and any(c.key == choice.key and c.taken == index for c in walk.choices)
            ]
            if not found:
                undecided = True
                parts.append(f"{_way(route)} (not followed)")
                continue
            worst_found = max(found, key=lambda v: _VERDICT_RANK[v])
            if _VERDICT_RANK[worst_found] > _VERDICT_RANK[verdict]:
                undecided = undecided or worst_found == UNKNOWN
                worse = True
            # One verdict, or how many of the paths over it came to each.
            came_to = _verdict_counts(found) if len(set(found)) > 1 else _VERDICT_TEXT[worst_found]
            parts.append(f"{_way(route)} ({came_to})")
        text = (
            f"{len(choice.routes)} routes to {choice.key[2]} cost the same, and the device picks one per connection: "
        )
        choice.item["text"] = text + "; ".join(parts) + "."
        if skipped:
            choice.item["text"] += " Not every path over them was followed."
        if _VERDICT_RANK[verdict] < _VERDICT_RANK[BLOCKED]:
            choice.item["status"] = UNKNOWN if undecided else PARTIAL if worse else INFO

    @staticmethod
    def _equal_cost_asymmetry(asymmetric: dict[str, str], request: list[_Walk], reply: list[_Walk]) -> None:
        """Says that equal-cost paths through other devices leave open which
        way a connection and its replies take."""
        ways = [{tuple(h["node"] for h in walk.hops) for walk in walks} for walks in (request, reply)]
        if all(len(found) == 1 for found in ways):
            return
        if asymmetric["status"] == "no":
            asymmetric["status"] = "unknown"
            asymmetric["text"] = "On the paths shown the replies take the same hops back."
        asymmetric["text"] += (
            " There are equal-cost paths through other devices, picked per connection and per direction, "
            "so the request and the replies of one connection may pass different devices."
        )

    @staticmethod
    def _direction_ports(walk: _Walk) -> dict[str, Any] | None:
        """The ports every item of a direction lets through: an item's own
        set, else its status for every port (``info`` counts for nothing).
        Ports of a walk that ended before the destination are at best unknown."""
        asked = walk.asked
        if not walk.hops or asked is None:
            return None
        found = port_sets.uniform(OK, asked)
        for each in walk.hops:
            for entry in each["items"]:
                if entry.get("ports") is not None:
                    found = port_sets.combine(found, port_sets.from_json(entry["ports"], asked))
                elif entry["status"] != INFO:
                    found = port_sets.combine(found, port_sets.uniform(entry["status"], asked))
        if not walk.delivered:
            found = port_sets.combine(found, port_sets.uniform(UNKNOWN, asked))
        return port_sets.to_json(found)

    def _asymmetry(self, request: _Walk, reply: _Walk) -> dict[str, str]:
        """Whether the replies pass the same devices as the request, in a
        sentence that names where the two ways part, then one sentence per
        side for the stateful firewalls that see only one of them."""
        if request.fallback or reply.fallback or not request.delivered or not reply.delivered:
            return {
                "status": "unknown",
                "text": "Part of a walk follows the links on the map or ended early, so whether the replies take the "
                "same hops back is not known.",
            }
        # The request's hops before its source was placed on a device's
        # local network (the device itself) never see the replies.
        there = [h["node"] for h in request.hops[request.placed_at or 0 :]]
        back = [h["node"] for h in reply.hops]
        if list(reversed(back)) == there:
            return {"status": "no", "text": "Replies take the same hops back."}
        expected = list(reversed(there))
        index = next(
            (i for i in range(min(len(back), len(expected))) if back[i] != expected[i]), min(len(back), len(expected))
        )
        source = show(reply.flow.src) if reply.hops else ""
        if index < len(back) and index < len(expected):
            text = f"Replies from {source} go from {self.label(back[index - 1]) if index else 'the destination'} to "
            text += f"{self.label(back[index])} instead of {self.label(expected[index])}, the way the request came."
        elif index == len(back):
            skipped = _and([self.label(g) for g in expected[index:]])
            text = f"Replies from {source} end at {self.label(back[-1])} and never pass {skipped}, "
            text += "which the request did."
        else:
            extra = _and([self.label(g) for g in back[index:]])
            text = f"Replies from {source} also pass {extra}, which the request did not."
        warnings = []
        unseen = [self.label(g) for g in back if g not in there and g is not None and self._stateful(g, there)]
        if unseen:
            verb, pronoun = ("has", "it") if len(unseen) == 1 else ("have", "they")
            warnings.append(
                f"{_and(unseen)} {verb} a stateful firewall that never saw the request: {pronoun} would drop the replies."
            )
        skipped_stateful = [self.label(g) for g in there if g not in back and g is not None and self._stateful(g, back)]
        if skipped_stateful:
            verb, pronoun = ("has", "its") if len(skipped_stateful) == 1 else ("have", "their")
            warnings.append(
                f"{_and(skipped_stateful)} {verb} a stateful firewall that sees the request but never the replies: "
                f"{pronoun} connection state never completes, so the rest of the connection can be dropped there."
            )
        return {"status": "yes", "text": " ".join([text, *warnings])}

    def _stateful(self, gid: Any, other_way: list) -> bool:
        """Whether a device's stateful firewall misses one direction of the
        connection. Not when all it applies is its account's policy, which
        keeps one state table, and a device of the same account is on the
        other direction's path."""
        block, org_ref = self.forwarding(gid)
        policies = [p for p in (block or {}).get("policies") or [] if isinstance(p, dict) and p.get("stateful", True)]
        if not policies:
            return False
        if all(_account_wide(str(p.get("applies") or "")) for p in policies):
            return not any(g is not None and self.forwarding(g)[1] == org_ref for g in other_way)
        return True

    # ── One direction ──────────────────────────────────────────────────────

    def _walk(
        self,
        start: _Arrival,
        flow: Flow,
        *,
        reply: bool,
        dest: Any,
        sessions: dict,
        passed: set,
        picks: dict[tuple, int] | None = None,
    ) -> _Walk:
        walk = _Walk(
            reply=reply, dest=dest, flow=flow, sessions=sessions, request_nodes=passed, picks=dict(picks or {})
        )
        walk.asked = _asked(flow, reply)
        seen: set[tuple[Any, str]] = set()
        arrival: _Arrival | None = start
        for _count in range(MAX_HOPS):
            if arrival is None:
                return walk
            key = (arrival.node, show(walk.flow.dst))
            if key in seen and walk.hops:
                walk.hops[-1]["items"].append(
                    item(
                        ROUTE,
                        BLOCKED,
                        "Routing loop",
                        f"The flow comes back to {self.label(arrival.node)} with the same destination.",
                    )
                )
                walk.ended = True
                return walk
            seen.add(key)
            if arrival.node is None:
                arrival = self._internet(arrival, walk)
                continue
            cloud = self._cloud_of(arrival.node)
            if cloud is not None:
                arrival = self._cloud(arrival, walk, *cloud)
                continue
            block, org_ref = self.forwarding(arrival.node)
            if block is not None and block.get("aci") and org_ref is not None:
                if org_ref not in self._aci:
                    self._aci[org_ref] = aci.Fabric(self.snapshots[org_ref])
                self._aci[org_ref].walk(self, arrival, walk, org_ref, block["aci"])
                return walk
            if block is not None and block.get("sdwan") and org_ref is not None:
                arrival = self._sdwan(arrival, walk, block, org_ref)
            elif block is not None:
                arrival = self._device(arrival, walk, block, org_ref)
            else:
                self._fallback(arrival, walk)
                arrival = None
            if walk.delivered or walk.ended:
                return walk
        if walk.hops:
            walk.hops[-1]["items"].append(item(ROUTE, UNKNOWN, "Path trace", f"The trace stops after {MAX_HOPS} hops."))
        walk.ended = True
        return walk

    # ── A device with forwarding data ──────────────────────────────────────

    def _sdwan(self, at: _Arrival, walk: _Walk, block: dict, org_ref: int) -> _Arrival | None:
        current = self._new_hop(at.node, at.edge, at.label)
        walk.hops.append(current)
        items, flow, routes = current["items"], walk.flow, block["routes"]
        node_id = next(node for org, node, _ in self.refs_of[at.node] if org == org_ref)
        node = self.snap_nodes[org_ref, node_id]
        if node.get("status") not in ("online", "alerting") or flow.dst_unknown or flow.src.version != 4:
            items.append(item(ROUTE, UNKNOWN, "SD-WAN", "The edge state or IPv4 endpoints are not confirmed."))
            return None
        vpn = at.service_vpn or (sdwan.service_vpn(routes, flow.src) if at.first else "")
        if not vpn:
            items.append(item(ROUTE, UNKNOWN, "SD-WAN", "The source does not identify one connected service VPN."))
            return None
        direction = "tunnel" if at.service_vpn else "service"
        current["in"] = at.label or f"Service VPN {vpn}"
        action = sdwan.policy(self.snapshots[org_ref].get("sdwan_policy"), node["site"], vpn, direction, flow, items)
        if not action:
            return None
        route = sdwan.lookup(routes, "0" if action == "internet" else vpn, flow.dst, items)
        if not route:
            return None
        prefix = route["prefix"]
        if action == "internet":
            if route["kind"] != "transport" or not _public_dst(flow) or walk.dest is not None:
                items.append(item(ROUTE, UNKNOWN, "VPN 0", "No confirmed internet exit to this destination."))
                return None
            current["out"] = route["interface"]
            text = f"{prefix} via {route['next_hop']} on {route['interface']} to the internet."
            items.append(item(ROUTE, OK, "VPN 0", text))
            walk.source_unknown = True
            walk.sdwan_breakout = True
            walk.source_text = "Manager does not report the translated public address"
            items.append(item(NAT, INFO, "Direct internet access", walk.source_text + "."))
            return _Arrival(node=None, kind="wan", label=current["out"], prev=at.node)
        if route["kind"] == "connected":
            if walk.dest not in (None, at.node) or sdwan.service_vpn(routes, flow.dst) != vpn:
                items.append(item(ROUTE, UNKNOWN, "SD-WAN", "The selected destination or its VPN is ambiguous."))
                return None
            current["out"] = route["interface"]
            items.append(item(ROUTE, OK, f"VPN {vpn}", f"{prefix} is connected on {route['interface']}."))
            walk.delivered = True
            return None
        if route["kind"] != "omp":
            items.append(item(ROUTE, UNKNOWN, f"VPN {vpn}", f"The next hop for {prefix} is not understood."))
            return None
        target = self.graph_of.get((org_ref, route["peer"]["org_node"]))
        remote, fabric = self.forwarding(target)
        if target is None or not (remote or {}).get("sdwan") or fabric != org_ref:
            items.append(item(ROUTE, UNKNOWN, "OMP", f"No unique edge in this fabric for {route['system_ip']}."))
            return None
        current["out"] = f"OMP to {self.label(target)}"
        items.append(item(ROUTE, OK, f"OMP, VPN {vpn}", f"{prefix} via {route['system_ip']} ({route['color']})."))
        links = [
            e for e in self.between.get(_pair(at.node, target), [])
            if e.get("provider") == "cisco_sdwan" and e.get("protocol") == "vpn" and e["from"] == at.node
            and str(e.get("id")).startswith(f"meraki:{org_ref}:")
        ]
        edge = sdwan.tunnel(route, links, items)
        if edge is None:
            return None
        return _Arrival(node=target, edge=edge["id"], kind="vpn", service_vpn=vpn,
                        label=f"VPN {vpn} from {self.label(at.node)}", prev=at.node)

    def _ingress(self, at: _Arrival, flow: Flow, interfaces: list[dict], routes: list[dict]) -> dict | None:
        """The interface the flow comes in on. Where it starts, the one whose
        subnet holds the source, or the interface of a connected route that
        holds it more narrowly: a network attached to an interface without
        being its subnet (a GlobalProtect pool on its tunnel interface)."""

        def named(name: str) -> dict | None:
            return next((i for i in interfaces if i.get("name") == name), None)

        if at.interface and named(at.interface):
            return named(at.interface)
        if at.via_ip:
            found = next((i for i in interfaces if i.get("ip") == at.via_ip), None)
            if found:
                return found
        if at.kind == "wan":
            wans = [i for i in interfaces if i.get("kind") == "wan"]
            return next((i for i in wans if i.get("ip") == show(flow.dst)), None) or next(
                (i for i in wans if i.get("enabled", True)), None
            )
        if at.first:
            best: dict | None = None
            longest = -1
            for interface in interfaces:
                if interface.get("ip") and interface["ip"] == show(flow.src):
                    return interface
                cidr = net(interface.get("cidr"))
                if cidr is not None and contains(cidr, flow.src) and cidr.prefixlen > longest:
                    best, longest = interface, cidr.prefixlen
            for entry in routes:
                if not isinstance(entry, dict) or entry.get("kind") != "connected" or not entry.get("enabled", True):
                    continue
                prefix = net(entry.get("prefix"))
                attached = named(str(entry.get("interface") or ""))
                if prefix is not None and attached is not None and contains(prefix, flow.src):
                    if prefix.prefixlen > longest:
                        best, longest = attached, prefix.prefixlen
            return best
        return named(at.label)

    def _device(self, at: _Arrival, walk: _Walk, block: dict, org_ref: int | None) -> _Arrival | None:
        gid = at.node
        current = self._new_hop(gid, at.edge)
        walk.hops.append(current)
        interfaces = [i for i in block.get("interfaces") or [] if isinstance(i, dict)]
        ingress = self._ingress(at, walk.flow, interfaces, block.get("routes") or [])
        ctx = _Hop(
            hop=current,
            items=current["items"],
            ingress=ingress,
            kind=at.kind or _iface_class(ingress),
            in_zone=str((ingress or {}).get("zone") or ""),
            missing=[str(n) for n in block.get("not_collected") or []],
            used=set(),
        )
        items = ctx.items
        current["in"] = at.label or (ingress or {}).get("name", "")
        vrf = str((ingress or {}).get("vrf") or "")
        self._classify(block, walk, ctx, vrf)

        # 1. NAT in: the session of the request for a reply, destination NAT for a request.
        if walk.reply:
            self._untranslate(gid, walk, items)
        else:
            self._dnat(gid, block, walk, ctx)
        if _blocked(items):
            return self._stop(walk, ctx)

        # 2. What the device applies to traffic coming in on that kind of interface.
        self._missing_sets(walk, ctx, {f"{ctx.kind}_in", "traffic"})
        self._sets(gid, block, walk, ctx, {f"{ctx.kind}_in", "traffic"}, None)
        if _blocked(items):
            return self._stop(walk, ctx)

        # Notes about what the device applies and Plexus does not collect.
        for name in ctx.missing:
            if (
                name in ctx.used
                or name in _MISSING_SETS
                or name in _MISSING_NAT
                or name in _MISSING_SNAT
                or _route_note(name)
            ):
                continue
            ctx.used.add(name)
            if name in _USER_NOTES and not self._from_remote_user(gid, walk):
                continue
            self._note(name, walk, items)

        # 3. Policy-based routes, then the route lookup.
        flow = walk.flow
        # Only where the trace starts: a walk that goes on from the holder of
        # a device's local address (``_local_source``) arrives first too, but
        # the user's own Split Tunnel rule already sent that flow out.
        if at.first and not walk.reply and current is walk.hops[0]:
            self._split_tunnel_note(gid, org_ref, block, flow, items)
        if flow.dst.prefixlen == flow.dst.max_prefixlen:
            own = next((i for i in interfaces if i.get("ip") == show(flow.dst)), None)
            if own is not None:
                items.append(
                    item(ROUTE, OK, "Interfaces", f"{show(flow.dst)} is an address of this device ({own['name']}).")
                )
                wrong = self._elsewhere(walk, gid, str(own.get("name") or ""))
                if wrong is not None:
                    items.append(wrong)
                    return self._stop(walk, ctx)
                self._routed_on_note(walk, gid, str(own.get("name") or ""))
                walk.delivered = True
                self._leftover_notes(walk, ctx)
                return None
        route_notes = [n for n in ctx.missing if _route_note(n)]
        chosen, vrf = self._policy_route(block, walk, ctx, interfaces, vrf)
        far = _dst_text(flow)
        route: dict | None
        narrower: list[dict] = []
        if chosen:
            route = chosen[0]
        else:
            routes = self._routes(gid, block, flow.dst, vrf)
            route, narrower = longest_route(routes, flow.dst, vrf)
            chosen = equal_routes(routes, route, vrf) if route is not None else []
        if len(chosen) > 1:
            key = (gid, vrf, str(chosen[0].get("prefix")))
            taken = min(walk.picks.get(key, 0), len(chosen) - 1)
            route = chosen[taken]
            text = f"{_way(route)}, one of {len(chosen)} routes to {key[2]} that cost the same."
            choice = _Choice(key, chosen, taken, item(ROUTE, INFO, EQUAL_COST, text[0].upper() + text[1:]))
            walk.choices.append(choice)
            items.append(choice.item)
        if flow.dst_unknown:
            # Only a route to internet addresses may hold an address nobody resolved.
            narrower = [r for r in narrower if _dst([str(r.get("prefix") or "")], flow) != NONE]
        if route is None:
            if flow.dst_unknown and narrower:
                prefixes = ", ".join(str(r.get("prefix")) for r in narrower[:3])
                text = f"No default route, and the address of {far} is not known: whether {prefixes} holds it is not known."
                items.append(item(ROUTE, UNKNOWN, "Route table", text))
            elif route_notes:
                ctx.used.update(route_notes)
                items.append(item(ROUTE, UNKNOWN, "Route table", f"No route to {far}; {_not_collected(route_notes)}."))
            else:
                items.append(item(ROUTE, BLOCKED, "Route table", f"No route to {far}."))
            return self._stop(walk, ctx)
        source = str(route.get("source") or "Route table")
        shared = "" if walk.reply or not route.get("peer") else self._cato_sites_sharing(org_ref, route, flow.dst)
        if shared:
            text = (
                f"{route['prefix']} is a range of several Cato sites: {shared}. "
                f"Which of them Cato sends {far} to is not collected."
            )
            items.append(item(ROUTE, UNKNOWN, "Network ranges", text))
            return self._stop(walk, ctx)
        if route.get("kind") == "blackhole":
            items.append(item(ROUTE, BLOCKED, source, f"{route['prefix']} is a blackhole route: the flow is dropped."))
            return self._stop(walk, ctx)
        split = [
            r
            for r in narrower
            if (r.get("next_hop"), r.get("peer"), r.get("interface"))
            != (route.get("next_hop"), route.get("peer"), route.get("interface"))
        ]
        if split:
            other = ", ".join(f"{r['prefix']} ({r.get('source') or r.get('kind')})" for r in split[:3])
            text = (
                f"If the address of {far} is in {other}, it is routed differently."
                if flow.dst_unknown
                else f"Part of {far} is routed differently: {other}."
            )
            items.append(item(ROUTE, PARTIAL, "Route table", text))
        egress = next((i for i in interfaces if route.get("interface") and i.get("name") == route["interface"]), None)

        if route.get("kind") == "connected":
            if egress is None:
                prefix = net(route.get("prefix"))
                egress = next((i for i in interfaces if net(i.get("cidr")) == prefix), None)
            name = (egress or {}).get("name") or route.get("interface") or route["prefix"]
            cloud = self._cloud_holding(flow.dst, gid) if self._cloud_of(gid) is None else None
            asked = None if walk.reply else self._network_asked(walk.dest, flow.dst)
            behind = [] if walk.reply or self._cloud_of(gid) is not None else self._own_networks(gid)
            elsewhere = cloud[1] if cloud is not None else asked
            if behind and elsewhere not in (None, gid, *behind) and not self._own_holding(flow.dst, gid):
                text = (
                    f"{route['prefix']} is connected on {name}: the traffic reaches {self._place_names(behind)}, where no "
                    f"collected range or subnet has {show(flow.dst)}. Whether it goes on to "
                    f"{self._place_names([elsewhere])} is not known."
                )
                items.append(item(ROUTE, UNKNOWN, source, text))
                return self._stop(walk, ctx)
            if cloud is not None and cloud[1] != gid:
                text = f"{route['prefix']} is connected on {name}: {show(flow.dst)} is in {self.label(cloud[1])}, "
                items.append(item(ROUTE, OK, source, text + "whose router takes it."))
                self._route_info(route_notes, walk, ctx)
                adapter, network, gateway = self._linked_networks(gid).get(cloud[1], (None, "", cloud[1]))
                target = {"node": gateway, "out": name, "out_kind": "lan", "address": (egress or {}).get("ip") or ""}
                if adapter is not None:
                    target["network"] = network
                return self._leave(at, walk, block, ctx, egress, target, route)
            if asked is not None and asked != gid:
                text = (
                    f"{route['prefix']} is connected on {name}, but which of the networks that use this address is "
                    f"behind {self.label(gid)} is not known, so neither is whether the traffic reaches "
                    f"{self._place_names([asked])}."
                )
                items.append(item(ROUTE, UNKNOWN, source, text))
                return self._stop(walk, ctx)
            listener = None if walk.reply else self._virtual_holder(walk.dest, gid, flow.dst, egress)
            if listener is not None:
                # The end asked about answers for the address without having
                # it on an interface: it takes the flow and decides it.
                text = f"{route['prefix']} is connected on {name}: {self.label(walk.dest)} answers for {show(flow.dst)}."
                items.append(item(ROUTE, OK, source, text))
                self._route_info(route_notes, walk, ctx)
                target = {"node": walk.dest, "out": name, "out_kind": _iface_class(egress), "interface": listener}
                return self._leave(at, walk, block, ctx, egress, target, route)
            wrong = self._elsewhere(walk, gid, str((egress or {}).get("name") or ""))
            if wrong is not None:
                items.append(item(ROUTE, INFO, source, f"{route['prefix']} is connected on {name}."))
                items.append(wrong)
                return self._stop(walk, ctx)
            items.append(item(ROUTE, OK, source, f"{route['prefix']} is connected: delivered on {name}."))
            self._route_info(route_notes, walk, ctx)
            current["out"] = name
            self._missing_sets(walk, ctx, {"lan_out", "any"})
            self._sets(gid, block, walk, ctx, {"lan_out", "any"}, egress)
            for note_name in ctx.missing:
                if note_name in _DELIVERY_NOTES:
                    ctx.used.add(note_name)
                    text = f"{note_name} is not collected: whether it takes the flow is not known."
                    items.append(item(NOTE, UNKNOWN, note_name, text))
            if _blocked(items):
                return self._stop(walk, ctx)
            if not walk.reply and any(
                isinstance(e, dict) and e.get("kind") in _DELIVERY_SNAT for e in block.get("nat") or []
            ):
                # The server sees the translated source, and answers to it.
                self._snat(gid, block, ctx, egress, "lan", route, walk)
            self._routed_on_note(walk, gid, str((egress or {}).get("name") or ""))
            walk.delivered = True
            self._leftover_notes(walk, ctx)
            return None

        target = self._route_target(gid, org_ref, route, egress, interfaces, items, source, _public_dst(flow))
        if is_default(route) and route_notes:
            # The route item of the lookup: unknown, since a learned route may be more specific.
            ctx.used.update(route_notes)
            lookup = next(i for i in reversed(items) if i["stage"] == ROUTE)
            ctx.default_lookup = (lookup, lookup["text"])
            lookup["status"] = UNKNOWN
            lookup["text"] += (
                f" Only the default route matches {far}; {_not_collected(route_notes)}, "
                "so a more specific route may exist."
            )
        else:
            if target.get("internet") and is_default(route) and not narrower and not _public_dst(flow):
                # A private destination that only the default route carries:
                # the table was collected and holds nothing closer to it.
                lookup = next(i for i in reversed(items) if i["stage"] == ROUTE)
                lookup["text"] += f" No other route covers {show(flow.dst)}, a private address."
            self._route_info(route_notes, walk, ctx)
        return self._leave(at, walk, block, ctx, target.get("egress", egress), target, route)

    def _virtual_holder(self, dest: Any, gid: Any, network: Network, egress: dict | None) -> str | None:
        """For a flow the device ``gid`` delivers on a connected network:
        the interface of ``dest``, the end asked about, on that network
        (``""`` when none is known), when ``dest`` is another device that
        answers for all of ``network`` without having it on an interface
        (``virtual_addresses`` of its block). ``None`` otherwise: the flow
        is delivered where it is."""
        if dest is None or dest == gid or dest not in self.nodes:
            return None
        block = self.forwarding(dest)[0] or {}
        listed = [str(c) for c in block.get("virtual_addresses") or []]
        if not listed or cover(listed, network) != FULL:
            return None
        near = net((egress or {}).get("ip"))
        for wanted in (near, network):
            if wanted is None:
                continue
            for entry in block.get("interfaces") or []:
                cidr = net(entry.get("cidr")) if isinstance(entry, dict) else None
                if cidr is not None and cidr.version == wanted.version and contains(cidr, wanted):
                    return str(entry.get("of") or entry.get("name") or "")
        return ""

    def _policy_route(
        self, block: dict, walk: _Walk, ctx: _Hop, interfaces: list[dict], vrf: str
    ) -> tuple[list[dict], str]:
        """The routes the route-map on the ingress interface sends the flow
        by (several when it shares the load), none when the route table
        decides, and the VRF the table is looked up in. Its notes become
        items of the hop."""
        flow, items = walk.flow, ctx.items
        policies = [p for p in block.get("policy_routes") or [] if isinstance(p, dict)]
        if not policies or flow.dst.version != 4:
            return [], vrf
        if ctx.ingress is None:
            for policy in policies:
                found = policy_routes.decide(policy, flow, walk.reply)
                if found.entry is not None or any(status != INFO for status, _w, _t in found.notes):
                    text = (
                        f"It applies to traffic coming in on {policy.get('interface')}, and the interface this flow "
                        "comes in on is not known: whether it sends the flow another way is not known."
                    )
                    items.append(item(ROUTE, UNKNOWN, f"Route-map {policy.get('map')}", text))
            return [], vrf
        bound = next((p for p in policies if self._iface_match(p.get("interface"), ctx.ingress)), None)
        if bound is None:
            return [], vrf
        found = policy_routes.decide(bound, flow, walk.reply)
        items.extend(item(ROUTE, status, where, text) for status, where, text in found.notes)
        entry = found.entry
        if entry is None:
            return [], vrf
        where = policy_routes.where_of(bound, entry)
        if entry.get("vrf") is not None:
            items.append(item(ROUTE, OK, where, f"Looks the flow up in VRF {entry['vrf'] or 'global'}."))
            vrf = str(entry["vrf"])
        hops, out = list(entry.get("next_hops") or []), str(entry.get("interface") or "")
        if not hops and not out:
            hops, out = list(entry.get("default_next_hops") or []), str(entry.get("default_interface") or "")
            if not hops and not out:
                return [], vrf
            best, _narrower = longest_route(block.get("routes") or [], flow.dst, vrf)
            if best is not None and not is_default(best):
                text = f"Its default next hop is not used: the route table holds {best['prefix']}."
                items.append(item(ROUTE, INFO, where, text))
                return [], vrf
        if show(flow.dst) in hops:
            return [], vrf  # the next hop is the destination: the connected route delivers it

        def way(next_hop: str, name: str) -> dict:
            kind = "blackhole" if name.lower().startswith("null") else "pbr"
            return {
                "prefix": show(flow.dst),
                "kind": kind,
                "next_hop": next_hop,
                "interface": name,
                "vrf": vrf,
                "source": where,
            }

        usable = []
        for next_hop in hops:
            address = net(next_hop)
            holder = next(
                (
                    i
                    for i in interfaces
                    if i.get("enabled", True)
                    and address is not None
                    and (cidr := net(i.get("cidr"))) is not None
                    and contains(cidr, address)
                ),
                None,
            )
            if holder is not None or entry.get("recursive"):
                usable.append(way(next_hop, str((holder or {}).get("name") or "")))
        if usable:
            if entry.get("tracks"):
                text = f"Its next hop holds while track {', '.join(entry['tracks'])} is up, which is not read."
                items.append(item(ROUTE, INFO, where, text))
            return (usable if entry.get("load_share") else usable[:1]), vrf
        if out:
            return [way("", out)], vrf
        text = (
            f"Matches the flow, but next hop {', '.join(hops)} is on no connected network that is up: "
            "the route table is followed instead."
        )
        items.append(item(ROUTE, UNKNOWN, where, text))
        return [], vrf

    def _routes(self, gid: Any, block: dict, dst: Network, vrf: str) -> list[dict]:
        """The routes the lookup for ``dst`` reads at a device: its block's.
        The failure simulation (``failure.FailureTracer``) answers with the
        routes the device would hold after a failure."""
        return block.get("routes") or []

    def _stop(self, walk: _Walk, ctx: _Hop) -> _Arrival | None:
        walk.ended = True
        self._leftover_notes(walk, ctx)
        return None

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
        """Where a route sends the flow: ``node`` (a graph node; ``None`` when
        it is not on the map, and an item says so), or ``internet``. The
        hop still applies its egress steps to a flow it cannot follow. Out of
        an interface into a network that was not collected but sits behind a
        known public address (``behind_ip``), a flow that is not for the
        internet goes to the device that answers on that address
        (``behind``). ``public_dst``: whether the flow is for the internet."""
        prefix = route["prefix"]
        peer = route.get("peer") or {}
        if peer.get("site") and org_ref is not None:
            site = str(peer["site"])
            name = self.site_names.get((org_ref, site), site)
            target = self.graph_of.get((org_ref, self.gateways.get((org_ref, site), "")))
            if target is None:
                items.append(item(ROUTE, UNKNOWN, source, f"{prefix} over AutoVPN to {name}, which is not on the map."))
                return {"node": None, "out": f"AutoVPN to {name}", "out_kind": "vpn"}
            items.append(item(ROUTE, OK, source, f"{prefix} over AutoVPN to {name}."))
            return {"node": target, "site": name, "out": f"AutoVPN to {name}", "out_kind": "vpn", "autovpn": org_ref}
        if peer.get("org_node") and org_ref is not None:
            target = self.graph_of.get((org_ref, str(peer["org_node"])))
            if target is None:
                items.append(item(ROUTE, UNKNOWN, source, f"{prefix} to {peer['org_node']}, which is not on the map."))
                return {"node": None, "out": f"Tunnel to {peer['org_node']}", "out_kind": "vpn"}
            items.append(item(ROUTE, OK, source, f"{prefix} over the tunnel to {self.label(target)}."))
            return {"node": target, "out": f"Tunnel to {self.label(target)}", "out_kind": "vpn"}
        hop_ip = str(route.get("next_hop") or "")
        if hop_ip:
            if egress is None:
                address = ipaddress.ip_address(hop_ip)
                egress = next(
                    (
                        i
                        for i in interfaces
                        if net(i.get("cidr")) is not None
                        and net(i.get("cidr")).version == address.version  # type: ignore[union-attr]
                        and address in net(i.get("cidr"))  # type: ignore[operator]
                    ),
                    None,
                )
            on = f" on {egress['name']}" if egress else ""
            text = f"{prefix} via {hop_ip}{on}."
            out = (egress or {}).get("name") or hop_ip
            out_kind = _iface_class(egress)
            owners = [g for g in self.ip_owner.get(hop_ip, []) if g != gid]
            linked = [g for g in owners if _pair(gid, g) in self.between]
            near = linked or [g for g in owners if self._sites_of(g) & self._sites_of(gid)]
            if len(owners) > 1 and not near and not set.intersection(*(self._sites_of(g) for g in owners)):
                # The address alone does not say which device: unrelated sites reuse it.
                names = ", ".join(sorted(self.label(g) for g in owners))
                text = (
                    f"{text[:-1]}: {hop_ip} is an address of several devices ({names}), and the map links none "
                    "of them to this one. Which of them is the next hop is not known."
                )
                items.append(item(ROUTE, UNKNOWN, source, text))
                return {"node": None, "out": out, "out_kind": out_kind, "egress": egress}
            if len(owners) == 1 and not near:
                # An address match alone: no link on the map, no shared site.
                name = self.label(owners[0])
                subnet, hop_net = net((egress or {}).get("cidr")), net(hop_ip)
                if egress is not None and subnet is not None and hop_net is not None and not contains(subnet, hop_net):
                    text = (
                        f"{text[:-1]}: {hop_ip} is an address of {name}, but the map does not link that device "
                        f"to this one, and {show(subnet)}, the subnet of {egress['name']}, does not hold {hop_ip}. "
                        "Whether that device is the next hop is not known."
                    )
                    items.append(item(ROUTE, UNKNOWN, source, text))
                    return {"node": None, "out": out, "out_kind": out_kind, "egress": egress}
                items.append(item(ROUTE, OK, source, text))
                # A note, so the route item stays the last of its stage for the lookup text.
                text = f"Next hop {hop_ip} was matched to {name} by its address only: no link on the map joins them."
                items.append(item(NOTE, INFO, NEXT_HOP, text))
                return {
                    "node": owners[0],
                    "out": out,
                    "out_kind": out_kind,
                    "via_ip": hop_ip,
                    "egress": egress,
                }
            if owners:
                items.append(item(ROUTE, OK, source, text))
                return {
                    "node": self._first_owner(near or owners),
                    "out": out,
                    "out_kind": out_kind,
                    "via_ip": hop_ip,
                    "egress": egress,
                }
            cloud = self._cloud_holding(hop_ip, gid)
            if cloud is not None and cloud[1] != gid:
                items.append(item(ROUTE, OK, source, f"{text[:-1]}, the router of {self.label(cloud[1])}."))
                return {
                    "node": cloud[1],
                    "out": out,
                    "out_kind": out_kind,
                    "address": (egress or {}).get("ip") or hop_ip,
                    "egress": egress,
                }
            if (is_default(route) or (route.get("kind") == "pbr" and public_dst)) and out_kind == "wan":
                items.append(item(ROUTE, OK, source, f"{text[:-1]}: to the internet."))
                return {"internet": True, "out": out, "out_kind": "wan", "egress": egress}
            items.append(item(ROUTE, UNKNOWN, source, f"{text[:-1]}: next hop {hop_ip} is not a device on the map."))
            return {"node": None, "out": out, "out_kind": out_kind, "egress": egress}
        behind = str((egress or {}).get("behind_ip") or "")
        if egress is not None and behind and (not is_default(route) or not public_dst):
            return self._behind(gid, prefix, egress, behind, items, source)
        to_internet = is_default(route) or (route.get("kind") == "pbr" and public_dst)
        if egress is not None and egress.get("kind") == "wan" and to_internet:
            items.append(item(ROUTE, OK, source, f"{prefix} out of {egress['name']}: to the internet."))
            return {"internet": True, "out": egress["name"], "out_kind": "wan", "egress": egress}
        where_to = f" out of {egress['name']}" if egress else ""
        items.append(item(ROUTE, UNKNOWN, source, f"{prefix}{where_to}: the device at the far end is not on the map."))
        return {
            "node": None,
            "out": (egress or {}).get("name") or "",
            "out_kind": _iface_class(egress),
            "egress": egress,
        }

    def _behind(self, gid: Any, prefix: str, egress: dict, behind: str, items: list[dict], source: str) -> dict:
        """The route item and target of a flow out of ``egress`` into a
        network that was not collected, which sits behind the public address
        ``behind``: the device that answers on it (the primary of a
        warm-spare pair first), else nowhere on the map."""
        name = str(egress.get("name") or "")
        target: dict[str, Any] = {
            "node": None,
            "out": name,
            "out_kind": _iface_class(egress),
            "egress": egress,
            "behind": behind,
        }
        owners = [g for g in self.ip_owner.get(behind, []) if g != gid]
        if not owners:
            text = (
                f"{prefix} out of {name}: the device at the far end is not on the map (no device on the map "
                f"answers on {behind}, the public address it connects from)."
            )
            items.append(item(ROUTE, UNKNOWN, source, text))
            return target
        owner = self._first_owner(owners)
        interfaces = (self.forwarding(owner)[0] or {}).get("interfaces") or []
        on = next((str(i.get("name")) for i in interfaces if isinstance(i, dict) and i.get("ip") == behind), "")
        whose = f"that device's {on}" if on else "an address of that device"
        text = (
            f"{prefix} out of {name}: the device is behind {self.label(owner)} "
            f"(the public address {behind} it connects from is {whose})."
        )
        items.append(item(ROUTE, OK, source, text))
        others = [self.label(g) for g in owners if g != owner]
        if others:
            # Another source draws the same site (a Cato IPsec site is the
            # Meraki appliance that terminates its tunnel), or a warm spare:
            # the reader sees which device the trace went on from.
            verb = "answers" if len(others) == 1 else "answer"
            text = f"{', '.join(others)} also {verb} on {behind}: the trace goes on from {self.label(owner)}."
            items.append(item(NOTE, INFO, "Public address", text))
        target["node"] = owner
        return target

    def _placement(self, gid: Any, owner: Any, flow: Flow) -> tuple[Network, dict] | None:
        """The local address ``pathtrace.placement`` found for the device of
        ``gid``, when it was seen on the network of ``owner``, the device
        that answers on the public address it sits behind."""
        found = self.placements.get(gid)
        if not isinstance(found, dict):
            return None
        address = net(found.get("ip"))
        if address is None or address.prefixlen != address.max_prefixlen or address.version != flow.src.version:
            return None
        sites = {
            (org_ref, str((self.snap_nodes.get((org_ref, node_id)) or {}).get("site") or ""))
            for org_ref, node_id, _provider in self.refs_of.get(owner, [])
        }
        seen_on = (found.get("org_ref"), str(found.get("network_id") or ""))
        return (address, found) if seen_on in sites else None

    def _local_source(self, gid: Any, walk: _Walk, ctx: _Hop, target: dict) -> _Arrival:
        """Step 5 of a flow out into a device's own network, which was not
        collected: the flow leaves with the device's local address. Where a
        client table placed the device, that address, and the walk goes on
        from the device that holds its subnet (when none on the map does,
        from the device that answers on the public address, and the replies
        are not traced); else the source is not known
        (any address from here on, so rule sets that name a source decide
        part of the traffic) and the walk goes on from the device that
        answers on the public address. Returns the arrival of step 7."""
        items = ctx.items
        owner = target["node"]
        placed = self._placement(gid, owner, walk.flow)
        gap = f"the hops between the device's network and {self.label(owner)} are not on the map."
        if placed is None:
            text = (
                "The traffic leaves with the device's local address, which is not collected, so rule sets "
                "ahead that name a source are decided for part of the traffic."
            )
            items.append(item(NAT, INFO, "Local address", text))
            anywhere = ipaddress.ip_network("::/0" if walk.flow.src.version == 6 else "0.0.0.0/0")
            walk.flow = replace(walk.flow, src=anywhere)
            walk.source_unknown = True
            items.append(item(LINK, UNKNOWN, f"Link to {self.label(owner)}", gap[0].upper() + gap[1:]))
            return _Arrival(node=owner, label=f"From the network behind {target['behind']}", prev=gid)
        address, found = placed
        where = [
            f"VLAN {found['vlan']}" if found.get("vlan") not in (None, "") else "",
            str(found.get("network_name") or ""),
        ]
        seen = f"seen by {found.get('source') or 'the client table'}"
        if found.get("device_name"):
            seen += f" at {found['device_name']}"
        if found.get("seen"):
            seen += f" on {found['seen']}"
        details = [" of ".join(w for w in where if w), seen]
        if found.get("description"):
            details.append(f"as {found['description']}")
        text = f"Leaves with the device's local address {show(address)} ({', '.join(d for d in details if d)})."
        items.append(item(NAT, OK, "Local address", text))
        walk.flow = replace(walk.flow, src=address)
        holders = self._holders(address)
        if not holders:
            text = f"{show(address)} is in no collected subnet: {gap}"
            items.append(item(LINK, UNKNOWN, f"Link to {self.label(owner)}", text))
            # No device on the map holds the address, so nothing says where
            # its replies go: they are not walked (a default route would
            # carry them off, through a PoP for one).
            walk.source_unknown = True
            walk.source_text = f"The device's local address {show(address)} is in no collected subnet"
            return _Arrival(node=owner, label=f"From the network behind {target['behind']}", prev=gid)
        holder = self._first_owner(holders)
        walk.placed_at, walk.placed_node = len(walk.hops), holder
        text = f"{show(address)} is in a subnet of {self.label(holder)}: the trace goes on from there."
        items.append(item(LINK, INFO, f"Link to {self.label(holder)}", text))
        return _Arrival(node=holder, first=True, prev=gid)

    def _direct_source(self, gid: Any, walk: _Walk, ctx: _Hop, egress: dict | None) -> None:
        """Step 5 of a request sent to the internet out of an interface into
        a device's own network (``behind_ip``; a Cato user's Split Tunnel
        rule sends it so): it leaves with the device's local address, and the
        network it is in gives it a public one on hops that are not walked.
        The replies go to that public address, never to the address the
        trace started with (a VPN address, which only the tunnel carries), so
        they are not traced. A source NAT of the hop itself that made the
        source public is the address the replies go to: nothing is changed."""
        behind = str((egress or {}).get("behind_ip") or "")
        if not behind or _public(walk.flow.src):
            return
        owners = [g for g in self.ip_owner.get(behind, []) if g != gid]
        placed = self._placement(gid, self._first_owner(owners), walk.flow) if owners else None
        local = f"the device's local address{f' {show(placed[0])}' if placed else ''}"
        through = f"the network behind {behind}"
        text = (
            f"The traffic leaves with {local}, not {show(walk.flow.src)}, and reaches the internet through "
            f"{through}. The hops there are not walked, so the public address it crosses the internet with "
            "is not known."
        )
        ctx.items.append(item(NAT, INFO, "Local address", text))
        walk.source_unknown = walk.direct_source = True
        walk.source_text = (
            f"The request leaves with {local} and reaches the internet through {through}, on hops that are not walked"
        )

    def _leave(
        self,
        at: _Arrival,
        walk: _Walk,
        block: dict,
        ctx: _Hop,
        egress: dict | None,
        target: dict,
        route: dict,
    ) -> _Arrival | None:
        """Steps 4 to 7 of a hop that forwards the flow: the rule sets on the
        way out, source NAT (or the local address of a flow into the
        device's own network, ``_local_source``), then the policy-based VPN
        selectors, which see the addresses as NAT left them, then the link."""
        gid = at.node
        items = ctx.items
        out_name = (egress or {}).get("name") or ""
        ctx.hop["out"] = target.get("out") or out_name
        out_kind = "wan" if target.get("internet") else target.get("out_kind") or "lan"

        # 4. On the way out, and what applies to all traffic: the real
        # addresses, the zone of the interface the route chose.
        self._missing_sets(walk, ctx, {f"{out_kind}_out", "any"})
        self._sets(gid, block, walk, ctx, {f"{out_kind}_out", "any"}, egress)
        if _blocked(items):
            return self._stop(walk, ctx)

        # 5. Source NAT. Into a device's own network that was not collected,
        # the flow leaves with the device's local address instead.
        before = walk.flow
        egress_policy = block.get("egress_policy")
        if not walk.reply and out_kind == "wan" and isinstance(egress_policy, dict):
            self._egress(gid, egress_policy, ctx, walk)
        elif not walk.reply:
            self._snat(gid, block, ctx, egress, out_kind, route, walk)
        if target.get("behind") and target.get("node") is not None:
            target = {**target, "arrival": self._local_source(gid, walk, ctx, target)}
        elif target.get("internet") and not walk.reply:
            self._direct_source(gid, walk, ctx, target.get("egress") or egress)

        # 6. A policy-based VPN on the egress interface. As on an ASA or FTD,
        # NAT comes first: the selectors see the translated source, which is
        # why a flow to a protected network needs a NAT exemption.
        flow = walk.flow
        selectors = [
            v for v in block.get("vpn") or [] if isinstance(v, dict) and v.get("interface") in ("", None, out_name)
        ]
        chosen = None
        for vpn in selectors:
            match = min(cover(vpn.get("local"), flow.src), _dst(vpn.get("remote"), flow))
            if match != NONE:
                chosen = (vpn, match)
                break
        if chosen is None and before.src != flow.src:
            for vpn in selectors:
                if min(cover(vpn.get("local"), before.src), _dst(vpn.get("remote"), before)) != NONE:
                    where = f"Site-to-site VPN {vpn.get('name') or ''}".strip()
                    text = (
                        f"The protected networks hold {show(before.src)}, but NAT made the source "
                        f"{show(flow.src)}, which they do not: the flow is not sent over the tunnel."
                    )
                    items.append(item(ROUTE, INFO, where, text))
                    break
        if chosen is not None:
            vpn, match = chosen
            where = f"Site-to-site VPN {vpn.get('name') or ''}".strip()
            peer = vpn.get("peer") or {}
            org_ref = self.forwarding(gid)[1]
            far = self.graph_of.get((org_ref, str(peer.get("org_node") or ""))) if org_ref is not None else None
            far_label = self.label(far) if far is not None else str(peer.get("org_node") or "its peer")
            status = str(vpn.get("status") or "unknown")
            if status == "down":
                text = f"The protected networks match, but the tunnel to {far_label} is down."
                items.append(item(ROUTE, BLOCKED, where, text))
                return self._stop(walk, ctx)
            text = f"The protected networks match: the flow goes over the tunnel to {far_label}"
            if ctx.default_lookup is not None and status == "up":
                # A default route and a crypto map is how a policy-based VPN is
                # built: the selector, not a learned route, says where the flow goes.
                lookup, base = ctx.default_lookup
                lookup["status"] = OK
                lookup["text"] = f"{base} The site-to-site VPN takes it from there."
            if status != "up":
                items.append(item(ROUTE, UNKNOWN, where, f"{text}, whose state is not known."))
            elif match == PART:
                items.append(item(ROUTE, PARTIAL, where, f"{text}. Only part of the traffic is protected."))
            else:
                items.append(item(ROUTE, OK, where, f"{text}."))
            if far is None:
                items.append(item(ROUTE, UNKNOWN, where, f"{far_label} is not on the map."))
                return self._stop(walk, ctx)
            name = str(vpn.get("name") or "").strip()
            target = {
                "node": far,
                "out": f"VPN {name} to {far_label}" if name else f"VPN to {far_label}",
                "out_kind": "vpn",
                "interface": self._tunnel_end(gid, far),
            }
            ctx.hop["out"] = target["out"]
            out_kind = "vpn"
        self._leftover_notes(walk, ctx)

        # 7. The link to the next device.
        if target.get("internet"):
            return _Arrival(node=None, kind="wan", label=ctx.hop["out"], prev=gid)
        nxt = target.get("node")
        if nxt is None:
            walk.ended = True
            return None
        if target.get("arrival") is not None:
            # No link on the map: the hops on the device's network are not collected.
            return target["arrival"]
        if target.get("autovpn") is not None:
            return self._autovpn(gid, nxt, target, walk, items)
        edge_id, passable = self._link(gid, nxt, items, "vpn" if out_kind == "vpn" else "")
        if not passable:
            walk.ended = True
            return None
        return _Arrival(
            node=nxt,
            edge=edge_id,
            kind="vpn" if out_kind == "vpn" else "",
            label=f"Tunnel from {self.label(gid)}" if out_kind == "vpn" else "",
            via_ip=target.get("via_ip", ""),
            interface=target.get("interface", ""),
            address=target.get("address", ""),
            network=target.get("network", ""),
            prev=gid,
        )

    def _tunnel_end(self, sender: Any, receiver: Any) -> str:
        """The interface a policy-based VPN from ``sender`` ends on at ``receiver``."""
        block, org_ref = self.forwarding(receiver)
        names = {node_id for ref, node_id, _p in self.refs_of.get(sender, []) if ref == org_ref}
        for vpn in (block or {}).get("vpn") or []:
            if isinstance(vpn, dict) and str((vpn.get("peer") or {}).get("org_node") or "") in names:
                return str(vpn.get("interface") or "")
        return ""

    def _autovpn(self, gid: Any, target: Any, info: dict, walk: _Walk, items: list[dict]) -> _Arrival | None:
        """Over AutoVPN tunnels that are up, through hubs when there is no direct one."""
        tunnels = self.tunnels.get(info["autovpn"], {})
        parent: dict[Any, tuple[Any, dict] | None] = {gid: None}
        queue = deque([gid])
        while queue:
            at = queue.popleft()
            if at == target:
                break
            for other, edge in tunnels.get(at, []):
                if other not in parent:
                    parent[other] = (at, edge)
                    queue.append(other)
        if target not in parent:
            down = [e for e in self.between.get(_pair(gid, target), []) if self._down(e)]
            state = f" (the direct tunnel is {down[0].get('status')})" if down else ""
            items.append(
                item(
                    LINK,
                    BLOCKED,
                    "AutoVPN",
                    f"No AutoVPN tunnel that is up joins {self.label(gid)} to {self.label(target)}{state}.",
                )
            )
            walk.ended = True
            return None
        path: list[tuple[Any, dict]] = []
        step: Any = target
        while parent[step] is not None:
            previous, edge = parent[step]  # type: ignore[misc]
            path.append((step, edge))
            step = previous
        path.reverse()
        site = info.get("site") or self.label(target)
        sender = gid
        for index, (node, edge) in enumerate(path):
            items.append(
                item(LINK, OK, f"Link to {self.label(node)}", f"AutoVPN tunnel, {edge.get('status') or 'up'}.")
            )
            if index == len(path) - 1:
                return _Arrival(
                    node=node,
                    edge=edge.get("id"),
                    kind="vpn",
                    label=f"AutoVPN from {self._site(gid) or self.label(gid)}",
                    prev=sender,
                )
            hub = self._new_hop(node, edge.get("id"), f"AutoVPN from {self._site(sender) or self.label(sender)}")
            hub["out"] = f"AutoVPN to {site}"
            hub["items"].append(item(ROUTE, INFO, "AutoVPN hub", f"AutoVPN hub, forwards to {site}."))
            walk.hops.append(hub)
            items = hub["items"]
            sender = node
        return None

    def _link(self, a: Any, b: Any, items: list[dict], prefer: str = "") -> tuple[Any, bool]:
        edges = self.between.get(_pair(a, b), [])
        where = f"Link to {self.label(b)}"
        if not edges:
            items.append(
                item(
                    LINK,
                    UNKNOWN,
                    where,
                    f"No link on the map between {self.label(a)} and {self.label(b)}; the route says otherwise.",
                )
            )
            return None, True
        up = [e for e in edges if not self._down(e)]
        if not up:
            # The route points at this link and only its state stops the flow:
            # say what kind of link it is and who reports it down.
            reporter = self._reporter(edges[0])
            if len(edges) == 1:
                only = edges[0]
                word = _LINK_WORDS.get(str(only.get("protocol") or ""), f"{only.get('protocol') or 'Link'} link")
                # Mid-sentence: "the IPsec tunnel", "the LAN link", "the cloud attachment".
                if word[1:2].islower():
                    word = word[0].lower() + word[1:]
                text = (
                    f"The {word} between {self.label(a)} and {self.label(b)} is down: "
                    f"{reporter} reports it {only.get('status')}."
                )
            else:
                states = ", ".join(sorted({str(e.get("status")) for e in edges}))
                text = (
                    f"Every link between {self.label(a)} and {self.label(b)} is down ({states}), as {reporter} reports."
                )
            items.append(item(LINK, BLOCKED, where, text))
            return edges[0].get("id"), False
        chosen = next((e for e in up if prefer and str(e.get("protocol", "")).startswith(prefer)), up[0])
        word = _LINK_WORDS.get(str(chosen.get("protocol") or ""), f"{chosen.get('protocol') or 'Link'} link")
        state = str(chosen.get("status") or "up")
        items.append(item(LINK, OK, where, f"{word}, {state}."))
        return chosen.get("id"), True

    # ── Rule sets ──────────────────────────────────────────────────────────

    def _note(self, name: str, walk: _Walk, items: list[dict]) -> None:
        items.append(item(NOTE, INFO, name, "Not collected, so not checked."))
        walk.not_checked.append(name)

    def _route_info(self, route_notes: list[str], walk: _Walk, ctx: _Hop) -> None:
        for name in route_notes:
            if name not in ctx.used:
                ctx.used.add(name)
                self._note(name, walk, ctx.items)

    def _leftover_notes(self, walk: _Walk, ctx: _Hop) -> None:
        """Missing rule sets this flow did not need: notes (an account-wide
        one only at the first hop that carries it)."""
        for name in ctx.missing:
            if name not in ctx.used and (name in _MISSING_SETS or name in _MISSING_NAT or name in _MISSING_SNAT):
                ctx.used.add(name)
                if name in _MISSING_SETS and _account_wide(_MISSING_SETS[name][0]) and self._once(walk, ctx, name):
                    continue
                self._note(name, walk, ctx.items)

    def _once(self, walk: _Walk, ctx: _Hop, name: str) -> str:
        """For an account-wide rule set: the label of the hop of this walk
        that already applied it, else ``""`` and this hop is recorded as the
        one that does."""
        key = (self.forwarding(ctx.hop["node"])[1], name)
        if key in walk.applied:
            return walk.applied[key]
        walk.applied[key] = str(ctx.hop["label"])
        return ""

    def _classify(self, block: dict, walk: _Walk, ctx: _Hop, vrf: str) -> None:
        """On a device that carries an account-wide rule set (a Cato PoP or
        the Cato Cloud), whether the flow is WAN traffic: its far end, the
        destination of a request or the source of a reply, is covered by a
        route of the device other than its default, that is a site's range
        or a user's address. What only the default route carries is internet
        traffic, whatever its address. Not known when only the default
        matches and the device's routes are not all collected."""
        kinds = [str(p.get("applies") or "") for p in block.get("policies") or [] if isinstance(p, dict)]
        kinds += [_MISSING_SETS[n][0] for n in ctx.missing if n in _MISSING_SETS]
        if not any(_account_wide(k) for k in kinds):
            return
        if walk.flow.dst_unknown and not walk.reply:
            # An application whose address nobody resolved is on the internet.
            ctx.wan = False
            return
        far = walk.flow.src if walk.reply else walk.flow.dst
        route, _narrower = longest_route(block.get("routes") or [], far, vrf)
        if route is not None and not is_default(route):
            ctx.wan = True
        elif not any(_route_note(n) for n in ctx.missing):
            ctx.wan = False

    def _applies_here(self, applies: str, classes: set, ctx: _Hop) -> bool | None:
        """Whether a rule set applies at this step; ``None`` for an
        account-wide one when the flow's class is not known."""
        if _account_wide(applies) and "traffic" in classes and ctx.wan is None:
            return None
        return _applies(applies, classes, ctx.wan)

    def _undecided(self, name: str, walk: _Walk, ctx: _Hop) -> dict[str, Any]:
        far = show(walk.flow.src if walk.reply else walk.flow.dst)
        notes = [n for n in ctx.missing if _route_note(n)]
        text = (
            f"Whether {name} apply is not known: no route but the default covers {far}, and "
            f"{_not_collected(notes)}, so it may be WAN traffic or internet traffic."
        )
        return item(POLICY, UNKNOWN, name, text)

    def _missing_sets(self, walk: _Walk, ctx: _Hop, classes: set) -> None:
        for name in ctx.missing:
            if name in ctx.used or name not in _MISSING_SETS:
                continue
            applies, stage = _MISSING_SETS[name]
            if self._applies_here(applies, classes, ctx) is False:
                continue
            ctx.used.add(name)
            earlier = self._once(walk, ctx, name) if _account_wide(applies) else ""
            if earlier:
                ctx.items.append(item(stage, INFO, name, f"Already noted at {earlier}."))
                continue
            verb = "are" if _plural(name) else "is"
            if walk.reply and name not in _STATELESS_MISSING:
                text = f"{name} {verb} not collected; stateful: the replies follow the request."
                ctx.items.append(item(stage, INFO, name, text))
                walk.not_checked.append(name)
            else:
                they = "they allow" if _plural(name) else "it allows"
                text = f"{name} {verb} not collected: whether {they} this flow is not known."
                ctx.items.append(item(stage, UNKNOWN, name, text))

    def _sets(self, gid: Any, block: dict, walk: _Walk, ctx: _Hop, classes: set, egress: dict | None) -> None:
        items = ctx.items
        out_zone = str((egress or {}).get("zone") or "")
        flow = self._seen(gid, walk)
        # What a prefilter takes past the access control policy: not known when its rules are not.
        unread = "Prefilter rules" in ctx.missing
        past = port_sets.Shares(_asked(flow, walk.reply)).past("") if unread else None
        for policy in block.get("policies") or []:
            if not isinstance(policy, dict):
                continue
            consulted = self._applies_here(str(policy.get("applies") or ""), classes, ctx)
            if consulted is False:
                continue
            bound = str(policy.get("interface") or "")
            at = ctx.ingress if policy.get("direction") == "in" else egress
            if bound and at is not None and not self._iface_match(bound, at):
                # An access list applied to another interface (bound by the
                # interface's name or by its zone).
                continue
            name = str(policy.get("name") or "Rule set")
            stage = ACL if policy.get("kind") == "acl" else POLICY
            if past is not None and past.all and policy.get("kind") == "firewall":
                items.append(item(stage, INFO, name, _NOTHING_LEFT))
                continue
            account_wide = _account_wide(str(policy.get("applies") or ""))
            earlier = self._once(walk, ctx, name) if account_wide else ""
            if earlier:
                verb = "noted" if consulted is None else "applied"
                items.append(item(stage, INFO, name, f"Already {verb} at {earlier}."))
                continue
            if walk.reply and policy.get("stateful", True):
                # An account's policy keeps one state table across its devices.
                org_ref = self.forwarding(gid)[1]
                passed = (
                    any(self.forwarding(g)[1] == org_ref for g in walk.request_nodes)
                    if account_wide
                    else gid in walk.request_nodes
                )
                if passed:
                    items.append(item(stage, INFO, name, STATEFUL_REPLY))
                else:
                    items.append(
                        item(
                            stage,
                            UNKNOWN,
                            name,
                            "Stateful, and the request did not pass this device: it would drop the replies.",
                        )
                    )
                continue
            if consulted is None:
                items.append(self._undecided(name, walk, ctx))
                continue
            policy = self._translated_here(gid, policy, walk)
            found, goes_past = self._evaluate(policy, flow, ctx.in_zone, out_zone, walk.reply, past)
            items.extend(found)
            past = goes_past or past
            if past is not None and past.all:
                # Nor do access control rules matter that were not collected (``_missing_sets``).
                for each in items:
                    if each["where"] == "Access control rules":
                        each.update(status=INFO, text=_NOTHING_LEFT)
            if any(i["status"] == BLOCKED for i in found):
                return

    @staticmethod
    def _translated_here(gid: Any, policy: dict, walk: _Walk) -> dict:
        """``policy`` without the rules bound to a destination NAT of this
        device (``translated_by``: the name of the NAT entry) that did not
        translate this flow: such a rule stands for what the entry lets
        through, and a flow sent straight to the translated address is not
        its traffic."""
        rules = policy.get("rules") or []
        if not any(isinstance(r, dict) and r.get("translated_by") for r in rules):
            return policy
        done = {
            str(s.get("name") or "")
            for s in walk.sessions.get(gid, [])
            if s["field"] == "dst" and s["translated"].overlaps(walk.flow.dst)
        }
        kept = [r for r in rules if not isinstance(r, dict) or not r.get("translated_by") or r["translated_by"] in done]
        return {**policy, "rules": kept}

    def _evaluate(
        self,
        policy: dict,
        flow: Flow,
        in_zone: str,
        out_zone: str,
        reply: bool = False,
        past: port_sets.Past | None = None,
    ) -> tuple[list[dict], port_sets.Past | None]:
        """The items of one rule set and, for a prefilter, what it takes
        ``past`` the access control policy that comes next, which has no say
        in that. An ``established`` rule matches only in the replies, and a
        stateless rule set matches those on their source ports.

        The first rule that covers all of the flow ends it. Those before it
        that cover some of it, or may apply to it, are ``taken``: each
        counts for the ports it is the first to decide (``ports.Shares``),
        and one that may apply only where the flow would go another way
        without it. The last item is the result, with the ports the rule
        set lets through."""
        name = str(policy.get("name") or "Rule set")
        stage = ACL if policy.get("kind") == "acl" else POLICY
        found: list[dict] = []
        decided: _Taken | None = None
        past = past if policy.get("kind") == "firewall" else None
        taken: list[_Taken] = [_FASTPATH] if past else []
        shares = port_sets.Shares(_asked(flow, reply), past)
        icmp = flow.protocol.startswith("icmp")
        rules = [r for r in policy.get("rules") or [] if isinstance(r, dict)]
        for rule in rules:
            if shares.done:
                break
            if not rule.get("enabled", True):
                continue
            fit = _fit(rule, flow, reply, in_zone, out_zone)
            match = min(
                protocol_match(rule.get("protocol"), flow.protocol),
                fit.cover,
                FULL if icmp else ports_match(rule.get("src_ports"), flow.src_ports),
                FULL if icmp else ports_match(rule.get("dst_ports"), flow.dst_ports),
            )
            if match == NONE:
                continue
            ported, owners = _port_match(rule, fit, flow, reply)
            exclusion, in_part, doubts = _excepted(ported, owners, shares)
            if exclusion:
                text = f"{_rule_name(rule)} does not apply: its {exclusion}."
                found.append(item(stage, INFO, name, text, rule.get("index")))
                continue
            this = _Taken(rule, fit, doubts)
            some = match == PART or in_part
            if some or ((fit.undecided or doubts) and not rule.get("opaque")):
                # One that logs changes nothing, whether it applies or not.
                if rule.get("action") != "monitor":
                    shares.take(ported)
                    taken.append(this)
                continue
            if rule.get("action") == "monitor":
                found.append(
                    item(stage, INFO, name, f"{_rule_name(rule)}: logs it, and evaluation goes on.", rule.get("index"))
                )
                continue
            decided = this
            break

        action = _action(decided.rule) if decided else str(policy.get("default") or "unknown")
        missing = ""
        if decided is None and not policy.get("complete", True):
            count = len({r.get("index") for r in rules})
            action, missing = "", f"only the first {count} rules were collected, and none {{}}"
        elif decided is None and _family(action) not in ("allow", "deny"):
            action, missing = "", "no rule {}, and the default action is not known"
        outcome = shares.close(action)
        # What decides the rest is not known: neither is the whole.
        status = UNKNOWN if outcome.rest and not action else outcome.status
        text = _outcome_text(outcome, taken, decided, action, missing, flow)
        first = taken[outcome.may[0]] if outcome.may else decided
        found.append(item(stage, status, name, text, first.rule.get("index") if first else None))
        found[-1]["ports"] = port_sets.to_json(outcome.ports)
        return found, shares.past(action) if policy.get("kind") == "prefilter" else None

    # ── NAT ────────────────────────────────────────────────────────────────

    @staticmethod
    def _iface_match(spec: Any, interface: dict | None) -> bool:
        """Whether ``spec`` names an interface, the one it is a further
        address of, or its zone (nothing named: any interface)."""
        wanted = str(spec or "").strip().lower()
        if not wanted:
            return True
        if interface is None:
            return False
        return wanted in {str(interface.get(key) or "").lower() for key in ("name", "of", "zone")}

    def _dnat(self, gid: Any, block: dict, walk: _Walk, ctx: _Hop) -> None:
        flow, items, ingress, kind = walk.flow, ctx.items, ctx.ingress, ctx.kind
        if kind == "wan":
            for name in ctx.missing:
                if name in _MISSING_NAT and name not in ctx.used:
                    ctx.used.add(name)
                    items.append(
                        item(
                            NAT,
                            UNKNOWN,
                            name,
                            f"{name} {'are' if _plural(name) else 'is'} not collected: whether a rule translates this flow is not known.",
                        )
                    )
        for entry in block.get("nat") or []:
            if not isinstance(entry, dict) or not entry.get("enabled", True) or not entry.get("translated_dst"):
                continue
            nat_kind = str(entry.get("kind") or "")
            if nat_kind in _MERAKI_DNAT:
                if kind != "wan" or entry.get("dst_interface") not in ("", None, (ingress or {}).get("name")):
                    continue
            elif nat_kind in ("vpn_nat", "interface_pat"):
                continue
            elif not self._iface_match(entry.get("src_interface"), ingress):
                continue
            original_dst = entry.get("original_dst") or ["any"]
            if [str(d).lower() for d in original_dst] == ["interface"]:
                ip = (ingress or {}).get("ip") or ""
                dst_match = FULL if ip and show(flow.dst) == ip else NONE
            else:
                dst_match = _dst(original_dst, flow)
            match = min(
                cover(entry.get("original_src") or ["any"], flow.src),
                dst_match,
                protocol_match(entry.get("protocol"), flow.protocol),
                FULL
                if flow.protocol.startswith("icmp")
                else ports_match(entry.get("original_port") or "any", flow.dst_ports),
            )
            if match == NONE:
                continue
            where = f"{_NAT_KINDS.get(nat_kind, 'NAT')} {entry.get('name') or ''}".strip()
            index = entry.get("index")
            if flow.dst_unknown and dst_match == PART:
                text = (
                    f"The rule translates {', '.join(str(d) for d in original_dst)}; the address of {_dst_text(flow)} "
                    "is not known, so whether it translates this flow is not known."
                )
                items.append(item(NAT, UNKNOWN, where, text, index))
                continue
            translated = _translate(
                flow.dst, list(original_dst), list(entry["translated_dst"]), (ingress or {}).get("ip") or ""
            )
            if translated is None or translated == flow.dst and entry.get("translated_dst") == original_dst:
                items.append(item(NAT, OK, where, "Identity NAT: the destination is left unchanged.", index))
                return
            port = _port_of(entry.get("translated_port"))
            new_ports = port if port and flow.dst_ports and flow.dst_ports[0] == flow.dst_ports[1] else flow.dst_ports
            text = f"Destination {show(flow.dst)} becomes {show(translated)}"
            if new_ports != flow.dst_ports and new_ports:
                text += f", port {new_ports[0]}"
            status = OK if match == FULL else PARTIAL
            if match == PART:
                text += "; only part of the traffic asked about is translated"
            items.append(item(NAT, status, where, text + ".", index))
            walk.sessions.setdefault(gid, []).append(
                {
                    "field": "dst",
                    "original": flow.dst,
                    "translated": translated,
                    "where": where,
                    "name": str(entry.get("name") or ""),
                }
            )
            allowed = entry.get("allowed_src") or ["any"]
            allowed_match = cover(allowed, flow.src)
            walk.flow = replace(flow, dst=translated, dst_ports=new_ports)
            if allowed_match == NONE:
                items.append(
                    item(
                        NAT,
                        BLOCKED,
                        where,
                        f"{show(flow.src)} is not among the sources the rule allows ({', '.join(allowed)}).",
                        index,
                    )
                )
            elif allowed_match == PART:
                items.append(
                    item(
                        NAT,
                        PARTIAL,
                        where,
                        f"Only part of {show(flow.src)} is among the sources the rule allows ({', '.join(allowed)}).",
                        index,
                    )
                )
            return

    def _snat(
        self, gid: Any, block: dict, ctx: _Hop, egress: dict | None, out_kind: str, route: dict, walk: _Walk
    ) -> None:
        flow, items, ingress = walk.flow, ctx.items, ctx.ingress
        if out_kind == "wan":
            for name in ctx.missing:
                if name in _MISSING_SNAT and name not in ctx.used:
                    ctx.used.add(name)
                    items.append(
                        item(
                            NAT,
                            UNKNOWN,
                            name,
                            "The deployment mode is not collected: whether this MX is in routed mode and hides "
                            f"{show(flow.src)} behind its uplink address is not known, so the source the next "
                            "hop sees is not known.",
                        )
                    )
        for entry in block.get("nat") or []:
            if not isinstance(entry, dict) or not entry.get("enabled", True) or not entry.get("translated_src"):
                continue
            nat_kind = str(entry.get("kind") or "")
            if nat_kind == "interface_pat" and out_kind != "wan":
                continue
            if nat_kind == "vpn_nat" and route.get("kind") != "autovpn":
                continue
            if nat_kind not in ("interface_pat", "vpn_nat") and not (
                self._iface_match(entry.get("src_interface"), ingress)
                and self._iface_match(entry.get("dst_interface"), egress)
            ):
                continue
            match = min(
                cover(entry.get("original_src") or ["any"], flow.src),
                _dst(
                    [d for d in entry.get("original_dst") or ["any"] if str(d).lower() != "interface"] or ["any"], flow
                ),
                protocol_match(entry.get("protocol"), flow.protocol),
            )
            if match == NONE:
                continue
            where = f"{_NAT_KINDS.get(nat_kind, 'NAT')} {entry.get('name') or ''}".strip()
            index = entry.get("index")
            if list(entry.get("translated_src") or []) == list(entry.get("original_src") or []):
                items.append(item(NAT, OK, where, "Identity NAT: the source is left unchanged.", index))
                return
            interface_ip = (egress or {}).get("ip") or ""
            translated = _translate(
                flow.src, list(entry.get("original_src") or []), list(entry["translated_src"]), interface_ip
            )
            if translated is None:
                name = (egress or {}).get("name") or "the egress interface"
                items.append(
                    item(
                        NAT,
                        OK,
                        where,
                        f"Source {show(flow.src)} becomes the address of {name}, which was not collected.",
                        index,
                    )
                )
                return
            items.append(
                item(
                    NAT,
                    OK if match == FULL else PARTIAL,
                    where,
                    f"Source {show(flow.src)} becomes {show(translated)}.",
                    index,
                )
            )
            walk.sessions.setdefault(gid, []).append(
                {"field": "src", "original": flow.src, "translated": translated, "where": where}
            )
            walk.flow = replace(flow, src=translated)
            return

    def _egress(self, gid: Any, policy: dict, ctx: _Hop, walk: _Walk) -> None:
        """Step 5 of a flow leaving to the internet from a block whose
        ``egress_policy`` decides its source (the Cato Cloud's network rules,
        ``cato.network_rules``): the rule's items, then the source becomes
        the address the rule leaves from, several candidates, or an unknown
        public address."""
        flow = walk.flow
        evaluate = _EGRESS_POLICIES.get(str(policy.get("kind") or ""))
        if evaluate is None:
            why = "The address the flow leaves with is not known: its egress policy is not one Plexus evaluates"
            decision: dict[str, Any] = {
                "items": [(NAT, UNKNOWN, str(policy.get("name") or "Egress policy"), f"{why}.", None)],
                "addresses": [],
                "unknown": why,
            }
        else:
            decision = evaluate(
                policy,
                flow.src,
                flow.dst,
                flow.protocol,
                flow.dst_ports,
                app=flow.app,
                dst_unknown=bool(flow.dst_unknown),
                user=self._seen(gid, walk).who or flow.user,
            )
        for stage, status, where, text, index in decision["items"]:
            ctx.items.append(item(stage, status, where, text, index))
        found = [n for n in (net(a) for a in decision["addresses"]) if n is not None and n.version == flow.src.version]
        if found:
            walk.sessions.setdefault(gid, []).append(
                {"field": "src", "original": flow.src, "translated": found[0], "where": cato_network_rules.EGRESS}
            )
            options = tuple(found) if len(found) > 1 else ()
            walk.flow = replace(flow, src=found[0], src_options=options, src_unknown="")
            return
        anywhere = ipaddress.ip_network("::/0" if flow.src.version == 6 else "0.0.0.0/0")
        why = str(decision.get("unknown") or "The address the flow leaves with is not known")
        walk.flow = replace(flow, src=anywhere, src_options=(), src_unknown=why)
        walk.source_unknown, walk.source_text = True, why

    def _untranslate(self, gid: Any, walk: _Walk, items: list[dict]) -> None:
        for session in walk.sessions.get(gid, []):
            flow = walk.flow
            if session["field"] == "src" and session["translated"].overlaps(flow.dst):
                items.append(
                    item(
                        NAT,
                        INFO,
                        session["where"],
                        f"Replies to {show(session['translated'])} are translated back to {show(session['original'])} by the session.",
                    )
                )
                walk.flow = replace(flow, dst=session["original"])
            elif session["field"] == "dst" and session["translated"].overlaps(flow.src):
                items.append(
                    item(
                        NAT,
                        INFO,
                        session["where"],
                        f"Replies from {show(session['translated'])} leave as {show(session['original'])}, translated back by the session.",
                    )
                )
                walk.flow = replace(flow, src=session["original"])

    # ── Clouds, the Internet, and devices without data ─────────────────────

    def _cloud(self, at: _Arrival, walk: _Walk, adapter: CloudAdapter, node_id: str) -> _Arrival | None:
        dest_hint = ""
        if walk.dest is not None:
            for org_ref, ref_node, _provider in self.refs_of.get(walk.dest, []):
                if org_ref == adapter.org_ref:
                    dest_hint = adapter.network_id(ref_node)
        entered = at.network or adapter.network_id(node_id)
        # A flow into a network other than the one the server asked about was
        # placed in (by a service's name or a network interface at its
        # address) is said to reach the wrong one below, more surely than
        # by the names collected here.
        here = self.graph_of.get((adapter.org_ref, adapter.node_of(entered))) if entered else None
        elsewhere = (
            here is not None
            and not at.first
            and not walk.reply
            and self._network_asked(walk.dest, walk.flow.dst) not in (None, here)
            and adapter.covers(walk.flow.dst, entered)
        )
        stranger = None if walk.reply or not entered or elsewhere else self._unnamed_here(walk.flow, adapter, entered)
        if stranger is not None:
            self._ends_in(at, walk, stranger[0], item(ROUTE, stranger[1], "Destination", stranger[2]))
            return None
        if entered and not at.first and not walk.reply and adapter.covers(walk.flow.dst, entered):
            # The network the flow came into has the address in its range: it
            # stays there, and does not go on to another one with that range.
            dest_hint = entered
            reached = self.graph_of.get((adapter.org_ref, adapter.node_of(entered)))
            asked = self._network_asked(walk.dest, walk.flow.dst)
            if asked is not None and reached is not None and asked != reached:
                text = (
                    f"Several networks use this address range: traffic to {show(walk.flow.dst)} reaches "
                    f"{self._place_names([reached])}, not the server asked about in {self._place_names([asked])}."
                )
                self._ends_in(at, walk, reached, item(ROUTE, BLOCKED, "Destination", text))
                return None
            # An end asked about that is no cloud network (a device, a site
            # VLAN with this range): the flow stays in this network, so it
            # ends at its edge, before the routes and security groups of a
            # network that is not the end are read. An address of a device
            # the trace follows itself is that device's to take on, and is
            # compared where it is delivered. Nor does the flow stay when the
            # network's own routes send the address on (an Azure route to a
            # virtual appliance): the walk goes where they lead.
            followed = any(self.forwarding(g)[0] is not None for g in self.ip_owner.get(show(walk.flow.dst), []))
            sent_on = adapter.sends_on(walk.flow.dst, at.address, entered)
            wrong = None if reached is None or followed or sent_on else self._elsewhere(walk, reached)
            if wrong is not None:
                self._ends_in(at, walk, reached, wrong)
                return None
            if reached is not None and not sent_on and not adapter.holds(walk.flow.dst, entered):
                text = (
                    f"Traffic to {show(walk.flow.dst)} reaches {self._place_names([reached])}: the address is in its "
                    "range, but in no collected subnet of it."
                )
                self._ends_in(at, walk, reached, item(ROUTE, UNKNOWN, "Destination", text))
                return None
        result = adapter.cross(
            walk.flow,
            reply=walk.reply,
            first=at.first,
            entry_address=at.address,
            entry_network=entered,
            src_network=adapter.network_id(node_id) if at.first else "",
            dst_network=dest_hint,
        )
        current = self._new_hop(at.node, at.edge, at.label)
        walk.hops.append(current)
        last = current
        for segment_node, found in result["segments"]:
            gid = self.graph_of.get((adapter.org_ref, segment_node))
            if gid is None or gid == last["node"]:
                last["items"].extend(found)
                continue
            edges = self.between.get(_pair(last["node"], gid), [])
            last = self._new_hop(gid, edges[0].get("id") if edges else None)
            last["items"].extend(found)
            walk.hops.append(last)
        walk.not_checked.extend(result.get("not_checked") or [])
        translated = net(result.get("translated_dst"))
        if translated is not None and not walk.reply:
            # A public address of an instance, delivered to its private one:
            # the replies leave from the public address again.
            walk.sessions.setdefault(at.node, []).append(
                {
                    "field": "dst",
                    "original": walk.flow.dst,
                    "translated": translated,
                    "where": f"{adapter.term} public address",
                    "cloud": adapter.org_ref,
                }
            )
            walk.flow = replace(walk.flow, dst=translated)
            moved = result.get("translated_ports")
            if moved:
                # An Azure Firewall DNAT rule that translates the port too.
                walk.flow = replace(walk.flow, dst_ports=(int(moved[0]), int(moved[1])))
        if result["kind"] == "delivered":
            # The address of an instance that is a device the trace follows
            # itself (a vMX, an FTDv) is not the end of the way unless that
            # device is the end: the replies to a source it hid behind its
            # uplink address are its to translate back and send on.
            device = self.graph_of.get((adapter.org_ref, str(result.get("instance") or "")))
            if (
                device is not None
                and device not in (walk.dest, last["node"])
                and self.forwarding(device)[0] is not None
            ):
                last["items"].append(
                    item(
                        ROUTE,
                        OK,
                        adapter.term,
                        f"{show(walk.flow.dst)} is an address of {self.label(device)}, which takes the flow from here.",
                    )
                )
                edge_id, passable = self._link(last["node"], device, last["items"])
                if not passable:
                    walk.ended = True
                    return None
                return _Arrival(node=device, edge=edge_id, via_ip=show(walk.flow.dst), prev=last["node"])
            wrong = self._elsewhere(walk, self._network_node(adapter, last["node"], entered))
            if wrong is not None and device != walk.dest:
                last["items"].append(wrong)
                walk.ended = True
                return None
            walk.delivered = True
            if not walk.reply and len(self._networks_holding(walk.flow.dst)) > 1:
                where = self._place_names([last["node"]])
                walk.notes.append(
                    f"{show(walk.flow.dst)} is in the range of several networks: this traffic reaches {where}."
                )
            return None
        if result["kind"] != "exit":
            walk.ended = True
            return None
        nxt = result.get("next") or {}
        if nxt.get("internet"):
            if walk.reply:
                self._public_reply(adapter, walk, last["items"])
            return _Arrival(node=None, label=f"From {adapter.term}", prev=last["node"])
        target = self.graph_of.get((adapter.org_ref, str(nxt.get("node") or "")))
        if target is None:
            last["items"].append(item(ROUTE, UNKNOWN, adapter.term, f"{nxt.get('node')} is not on the map."))
            walk.ended = True
            return None
        address = str(result.get("address") or "")
        edge_id, passable = self._link(last["node"], target, last["items"], "" if address else "vpn")
        if not passable:
            walk.ended = True
            return None
        device = None if address else self._behind_peer(last["node"], target, walk)
        if device is not None:
            target, edge_id = device, self.between[_pair(last["node"], device)][0].get("id")
        return _Arrival(
            node=target,
            edge=edge_id,
            kind="" if address else "vpn",
            label="" if address else f"VPN from {adapter.term}",
            via_ip=address,
            prev=last["node"],
        )

    def _network_node(self, adapter: CloudAdapter, gid: Any, entered: str) -> Any:
        """The VPC or VNet a flow delivered at the cloud node ``gid`` is in:
        the node's own, else the one the flow came into, else the node."""
        own = [adapter.network_id(n) for o, n, _p in self.refs_of.get(gid, []) if o == adapter.org_ref]
        for network in (*own, entered):
            found = self.graph_of.get((adapter.org_ref, adapter.node_of(network))) if network else None
            if found is not None:
                return found
        return gid

    def _networks_holding(self, address: Network) -> set[Any]:
        """The VPCs and VNets that have ``address`` in their range or in a
        collected subnet."""
        found = {
            self.graph_of.get((adapter.org_ref, adapter.node_of(network)))
            for adapter in self.clouds.values()
            for network, ranges in adapter.ranges.items()
            if any(contains(cidr, address) for cidr in ranges)
        }
        for entry in self.subnets:
            cidr = net(entry.get("cidr")) if entry.get("kind") in _CLOUD_SUBNET_KINDS else None
            if cidr is not None and contains(cidr, address):
                found.add(self.graph_of.get((int(entry.get("org_ref", 0)), str(entry.get("node_id") or ""))))
        return found - {None}

    def _ends_in(self, at: _Arrival, walk: _Walk, reached: Any, why: dict) -> None:
        """The end of a flow that came into the network ``reached`` (through
        a cloud gateway, or not) and is not delivered there, with ``why``."""
        current = self._new_hop(at.node, at.edge, at.label)
        walk.hops.append(current)
        if at.node != reached:
            edges = self.between.get(_pair(at.node, reached), [])
            current = self._new_hop(reached, edges[0].get("id") if edges else None)
            walk.hops.append(current)
        current["items"].append(why)
        walk.ended = True

    def _behind_peer(self, gateway: Any, peer: Any, walk: _Walk) -> Any:
        """The device whose VPN tunnel ends on the cloud ``gateway``, when
        the cloud knows the far end only as ``peer``, a node with nothing
        collected: a Cato IPsec site, whose peer address is the PoP's. Only
        when a single device is linked to the gateway (for the replies, of
        those the request passed)."""
        if self.forwarding(peer)[0] is not None or self._cloud_of(peer) is not None:
            return None
        devices = [g for g in self.linked.get(gateway, []) if self.forwarding(g)[0] is not None]
        if walk.reply:
            devices = [g for g in devices if g in walk.request_nodes]
        return devices[0] if len(devices) == 1 else None

    def _public_reply(self, adapter: CloudAdapter, walk: _Walk, items: list[dict]) -> None:
        """A reply leaving a cloud to the internet from an instance whose
        public address the request was sent to leaves from that address."""
        for sessions in walk.sessions.values():
            for session in sessions:
                if (
                    session.get("cloud") == adapter.org_ref
                    and session["field"] == "dst"
                    and session["translated"].overlaps(walk.flow.src)
                ):
                    text = (
                        f"Replies from {show(session['translated'])} leave as {show(session['original'])}, "
                        "its public address."
                    )
                    items.append(item(NAT, INFO, session["where"], text))
                    walk.flow = replace(walk.flow, src=session["original"])
                    return

    def _translated_by(self, walk: _Walk, address: Network) -> Any:
        """The device that translated a request's source to ``address``,
        where the replies to it go back to."""
        for gid, sessions in walk.sessions.items():
            if any(s["field"] == "src" and contains(s["translated"], address) for s in sessions):
                return gid
        return None

    def _internet(self, at: _Arrival, walk: _Walk) -> _Arrival | None:
        current = self._new_hop(None, None, at.label)
        walk.hops.append(current)
        items = current["items"]
        flow = walk.flow
        target = walk.dest
        if walk.reply and flow.dst.prefixlen == flow.dst.max_prefixlen:
            target = self._translated_by(walk, flow.dst) or target
        if target is None and flow.dst.prefixlen == flow.dst.max_prefixlen:
            owners = self.ip_owner.get(show(flow.dst)) or [
                g for public, g in self.nat_owner if contains(public, flow.dst)
            ]
            target = self._first_owner(owners) if owners else None
        if target is not None and target != at.prev:
            if not _public_dst(flow):
                items.append(
                    item(
                        ROUTE,
                        UNKNOWN,
                        "Internet",
                        f"{show(flow.dst)} is a private address: the internet path to it is not on the map.",
                    )
                )
                walk.ended = True
                return None
            cloud = self._cloud_of(target)
            direct = walk.direct_source and flow.src.prefixlen > 0
            # A source that is not known and still one private address is a
            # device's local address no collected subnet holds.
            private = not walk.source_unknown or flow.src.prefixlen > 0
            if not walk.reply and not _public(flow.src) and (direct or (cloud is not None and private)):
                # No NAT on the way gave the private source a public address
                # the trace knows: a cloud's filters never see the private
                # one, nor does any device on the map past the internet see
                # the address a directly sent request started with.
                why = (
                    f"The address the flow crosses the internet with is not known: no NAT on the way translated "
                    f"{show(flow.src)}, a private address"
                )
                if direct:
                    why = f"The address the flow crosses the internet with is not known: {_sentence_item(walk.source_text)}"
                items.append(
                    item(NAT, INFO, "Internet", f"{why}. From here on the source is an unknown public address.")
                )
                anywhere = ipaddress.ip_network("::/0" if flow.src.version == 6 else "0.0.0.0/0")
                walk.flow = replace(flow, src=anywhere, src_options=(), src_unknown=why)
                walk.source_unknown, walk.source_text = True, why
            if cloud is not None or self.forwarding(target)[0] is not None:
                name = self.public_names.get(show(flow.dst)) if cloud is not None else None
                where = f"{name} ({show(flow.dst)}) in {self.label(target)}" if name else self.label(target)
                items.append(item(ROUTE, OK, "Internet", f"Crosses the internet to {where}."))
                return _Arrival(node=target, kind="" if cloud else "wan", label="Internet", prev=None)
            items.append(
                item(ROUTE, UNKNOWN, "Internet", f"The internet path to {self.label(target)} is not on the map.")
            )
            walk.ended = True
            return None
        if _public_dst(flow):
            where = f"{_dst_text(flow)}, whose address is not known," if flow.dst_unknown else show(flow.dst)
            text = f"{where} is on the internet: the trace ends where the flow leaves the map."
            items.append(item(ROUTE, OK, "Internet", text))
            walk.delivered = True
            return None
        items.append(item(ROUTE, UNKNOWN, "Internet", f"The internet path to {show(flow.dst)} is not on the map."))
        walk.ended = True
        return None

    def _fallback(self, at: _Arrival, walk: _Walk) -> None:
        gid = at.node
        current = self._new_hop(gid, at.edge, at.label)
        walk.hops.append(current)
        walk.fallback = True
        self._predates(gid, walk)
        current["items"].append(
            item(
                NOTE,
                UNKNOWN,
                "Routing and policy",
                f"No routing or policy data was collected for {self.label(gid)}; the rest of this path follows the "
                "links on the map.",
            )
        )
        if gid == walk.dest:
            walk.delivered = True
            return
        if walk.dest is None:
            current["items"].append(
                item(ROUTE, UNKNOWN, "Path", "The destination is not on the map, so the path ends here.")
            )
            walk.ended = True
            return
        path = self._shortest(gid, walk.dest)
        if path is None:
            current["items"].append(
                item(LINK, UNKNOWN, "Path", f"No link that is up leads from here to {self.label(walk.dest)}.")
            )
            walk.ended = True
            return
        for node, edge in path:
            self._predates(node, walk)
            passed = self._new_hop(node, edge.get("id"))
            passed["items"].append(
                item(
                    NOTE,
                    UNKNOWN,
                    "Routing and policy",
                    f"Passed over the links on the map: routing and policy at {self.label(node)} were not evaluated.",
                )
            )
            walk.hops.append(passed)
        walk.delivered = True

    def _shortest(self, start: Any, goal: Any) -> list[tuple[Any, dict]] | None:
        """The cheapest way over links that are up: ``[(node, edge into it)]``."""
        best: dict[Any, int] = {start: 0}
        parent: dict[Any, tuple[Any, dict]] = {}
        heap: list[tuple[int, int, Any]] = [(0, 0, start)]
        order = 0
        while heap:
            cost, _order, at = heapq.heappop(heap)
            if at == goal:
                break
            if cost > best.get(at, cost) or (at != start and at in self._attachment_ends):
                continue
            for other, step, edge in self.adjacency.get(at, []):
                total = cost + step
                if total < best.get(other, total + 1):
                    best[other] = total
                    parent[other] = (at, edge)
                    order += 1
                    heapq.heappush(heap, (total, order, other))
        if goal not in parent:
            return None
        path: list[tuple[Any, dict]] = []
        node = goal
        while node != start:
            previous, edge = parent[node]
            path.append((node, edge))
            node = previous
        return list(reversed(path))

    def _predates(self, gid: Any, walk: _Walk) -> None:
        """A note when the node's snapshot was collected before forwarding data existed."""
        for org_ref, _node_id, provider in self.refs_of.get(gid, []):
            snapshot = self.snapshots.get(org_ref) or {}
            if snapshot.get("not_kept"):
                # A trace as of a past date (``routes.past_paths``).
                if snapshot["not_kept"] not in walk.notes:
                    walk.notes.append(snapshot["not_kept"])
                continue
            kind = str(snapshot.get("provider") or provider or "meraki")
            if kind not in _PROVIDER_NAMES:
                continue
            if any(isinstance(n, dict) and n.get("forwarding") for n in snapshot.get("nodes") or []):
                continue
            note = (
                f"{_PROVIDER_NAMES[kind]} {self._account(org_ref)}: "
                "the snapshot predates forwarding data; collect it again."
            )
            if note not in walk.notes:
                walk.notes.append(note)


def trace(
    graph: dict,
    snapshots: dict[int, dict],
    clouds: dict[int, Any],
    host_forwarding: dict[int, dict],
    subnets: list[dict],
    source: str,
    destination: str,
    **options: Any,
) -> dict[str, Any]:
    """Build a ``Tracer`` and trace one flow."""
    return Tracer(graph, snapshots, clouds, host_forwarding, subnets).trace(source, destination, **options)
