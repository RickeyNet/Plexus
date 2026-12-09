"""The reach of a range a site holds: routed across the network, local to
the site, or translated (VPN NAT) into the VPN under another range. No I/O.

A branch template reuses the same VLANs and subnets at every site. Those
ranges overlap by design while each stays local; only a range advertised
into the site-to-site VPN reaches the other sites. IPAM classifies the
overlaps of the ranges sites hold by the reach of each side, so the shared
local ranges of a template are not reported as conflicts.

Reach comes from the platform first (``in_vpn``: Meraki's VPN participation
of each local subnet; a VLAN's VPN NAT subnet); a reach rule fills it in
where the platform says nothing (``in_vpn`` is ``None``). A rule is a dict
with ``id``, ``subnet`` (a CIDR), ``site_key`` (an owner key, ``""`` for
every owner) and ``reach`` (one of :data:`RULE_REACHES`); the rules are
stored in ``ipam_reach_rules``.

An owner key names who holds a range, the same string the IPAM overview's
overlap check groups by: :func:`topology_owner_key` for a site of a
Topology collection, :func:`cloud_owner_key` for a VPC or VNet.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from typing import Any

# The range is advertised into the VPN: other sites route to it.
REACH_ROUTED = "routed"
# The range stays at the site: no other site reaches it.
REACH_LOCAL = "local"
# The range is advertised into the VPN under a translated range (Meraki VPN
# subnet translation): the real range stays local, the translated one is
# routed.
REACH_NAT = "nat"
# Nothing says.
REACH_UNKNOWN = "unknown"
REACHES = (REACH_ROUTED, REACH_LOCAL, REACH_NAT, REACH_UNKNOWN)

# The reach a rule may set. VPN NAT comes only from the platform: its
# translated range differs per site.
RULE_REACHES = (REACH_ROUTED, REACH_LOCAL)

# Where a resolved reach came from.
REACH_SOURCE_DISCOVERED = "discovered"
REACH_SOURCE_RULE = "rule"


def topology_owner_key(row: Mapping[str, Any]) -> str:
    """The owner key of a site of a Topology collection (an ``ipam_subnets``
    row: ``org_ref`` and ``site_id``)."""
    return f"topology:{row.get('org_ref')}:{row.get('site_id')}"


def cloud_owner_key(provider: str, resource: str) -> str:
    """The owner key of a cloud network (a VPC, a VNet) by its provider and
    resource UID (or name when it has none)."""
    return f"cloud:{provider}:{resource}"


def derive_reach(in_vpn: bool | None, nat_subnet: str = "") -> str:
    """The reach the platform reports: ``in_vpn`` is whether the site
    advertises the range into the VPN (``None``: not known), ``nat_subnet``
    the range it is advertised as when translated."""
    if in_vpn is None:
        return REACH_UNKNOWN
    if not in_vpn:
        return REACH_LOCAL
    return REACH_NAT if nat_subnet else REACH_ROUTED


def _network(cidr: Any) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    try:
        return ipaddress.ip_network(str(cidr or "").strip(), strict=False)
    except ValueError:
        return None


def match_rule(rules: Iterable[Mapping[str, Any]], cidr: str, owner_key: str) -> Mapping[str, Any] | None:
    """The rule for the range ``cidr`` held by ``owner_key``: of the rules
    whose subnet holds the range (the same range or a larger one) and that
    name this owner or every owner (``site_key`` ``""``), one naming the
    owner wins over one for every owner, then the most specific subnet.
    ``None`` when none applies."""
    net = _network(cidr)
    if net is None:
        return None
    best: Mapping[str, Any] | None = None
    best_rank: tuple[int, int] = (-1, -1)
    for rule in rules:
        site_key = str(rule.get("site_key") or "")
        if site_key and site_key != owner_key:
            continue
        rule_net = _network(rule.get("subnet"))
        if rule_net is None or rule_net.version != net.version or not net.subnet_of(rule_net):  # type: ignore[arg-type]
            continue
        rank = (1 if site_key else 0, rule_net.prefixlen)
        if rank > best_rank:
            best, best_rank = rule, rank
    return best


def resolve_reach(
    cidr: str,
    owner_key: str,
    in_vpn: bool | None,
    nat_subnet: str = "",
    rules: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The reach of the range ``cidr`` held by ``owner_key``.

    What the platform reports wins; a rule applies only when it says
    nothing. Returns ``reach``, ``reach_source`` (:data:`REACH_SOURCE_DISCOVERED`,
    :data:`REACH_SOURCE_RULE`, ``""`` when unknown), ``nat_subnet`` (the
    translated range of a VPN NAT range, else ``""``), ``rule_id`` (the
    rule that matched, else ``None``) and ``rule_disagrees`` (a rule
    matched but the platform reports another reach)."""
    discovered = derive_reach(in_vpn, nat_subnet)
    rule = match_rule(rules, cidr, owner_key)
    rule_reach = str(rule.get("reach") or "") if rule is not None else ""
    if rule_reach not in RULE_REACHES:
        rule, rule_reach = None, ""
    rule_id = rule.get("id") if rule is not None else None
    if discovered != REACH_UNKNOWN:
        # A VPN NAT range is local where it is, so a "local" rule agrees.
        agrees = rule_reach in ("", discovered) or (discovered == REACH_NAT and rule_reach == REACH_LOCAL)
        return {
            "reach": discovered,
            "reach_source": REACH_SOURCE_DISCOVERED,
            "nat_subnet": nat_subnet if discovered == REACH_NAT else "",
            "rule_id": rule_id,
            "rule_disagrees": not agrees,
        }
    if rule_reach:
        return {
            "reach": rule_reach,
            "reach_source": REACH_SOURCE_RULE,
            "nat_subnet": "",
            "rule_id": rule_id,
            "rule_disagrees": False,
        }
    return {"reach": REACH_UNKNOWN, "reach_source": "", "nat_subnet": "", "rule_id": None, "rule_disagrees": False}


# What two owners holding overlapping ranges amounts to, most serious first.
# Both advertise it into the VPN: traffic for one goes to the wrong site.
OVERLAP_VPN_CONFLICT = "vpn_conflict"
# One advertises it, another keeps it local: the sites that keep it local
# route it to themselves and cannot reach the advertised one.
OVERLAP_SHADOWED = "shadowed"
# The reach of a side is not known.
OVERLAP_UNKNOWN = "overlap"
# Every side keeps it local: the reuse of a site template, not a finding.
OVERLAP_SHARED_LOCAL = "shared_local"
OVERLAP_KINDS = (OVERLAP_VPN_CONFLICT, OVERLAP_SHADOWED, OVERLAP_UNKNOWN, OVERLAP_SHARED_LOCAL)


def is_local_reach(reach: str) -> bool:
    """The range stays at its site: local, or the real range of a VPN NAT
    (its translated range is what the VPN carries)."""
    return reach in (REACH_LOCAL, REACH_NAT)


def reach_counts(reaches: Iterable[str]) -> dict[str, int]:
    """How many of ``reaches`` are each reach, every reach of
    :data:`REACHES` listed (an unrecognised one counts as unknown)."""
    counts = dict.fromkeys(REACHES, 0)
    for reach in reaches:
        counts[reach if reach in counts else REACH_UNKNOWN] += 1
    return counts


def group_kind(reaches: Iterable[str]) -> str:
    """The kind of the same range held by several owners, by the reach of
    each: two or more routed is a VPN conflict; exactly one routed beside
    local ones is shadowed; else any unknown is an overlap; all local is a
    shared local range."""
    counts = reach_counts(reaches)
    local = counts[REACH_LOCAL] + counts[REACH_NAT]
    if counts[REACH_ROUTED] >= 2:
        return OVERLAP_VPN_CONFLICT
    if counts[REACH_ROUTED] == 1 and local:
        return OVERLAP_SHADOWED
    if counts[REACH_UNKNOWN]:
        return OVERLAP_UNKNOWN
    return OVERLAP_SHARED_LOCAL


def pair_kind(reach_a: str, reach_b: str) -> str | None:
    """The kind of a range inside another owner's range, by the reach of
    each side; ``None`` when both stay local (no finding)."""
    routed = (reach_a == REACH_ROUTED) + (reach_b == REACH_ROUTED)
    if routed == 2:
        return OVERLAP_VPN_CONFLICT
    if REACH_UNKNOWN in (reach_a, reach_b) or reach_a not in REACHES or reach_b not in REACHES:
        return OVERLAP_UNKNOWN
    if routed == 1:
        return OVERLAP_SHADOWED
    return None


def overlap_rank(kind: str) -> int:
    """Sort key of an overlap kind: the most serious first."""
    return OVERLAP_KINDS.index(kind) if kind in OVERLAP_KINDS else len(OVERLAP_KINDS)


# The words a reach split names each reach by, in the order it lists them.
_SPLIT_WORDS = ((REACH_LOCAL, "local"), (REACH_NAT, "VPN NAT"), (REACH_ROUTED, "routed"), (REACH_UNKNOWN, "unknown"))


def reach_split_text(counts: Mapping[str, Any], separator: str = ", ") -> str:
    """The reach of the owners of a range in words, such as "local at 38,
    routed at 2"; ``""`` when no owner is counted."""
    parts = [f"{word} at {int(counts.get(reach) or 0)}" for reach, word in _SPLIT_WORDS if counts.get(reach)]
    return separator.join(parts)


# A range a site holds inside the address space of a cloud network (a VPC, a
# VNet) that is not a finding; IPAM's overlap check lists these apart
# (``cloud_ranges``). The site sits in the network: every LAN range it holds
# lies inside the network's ranges (a Cato vSocket or Appgate site there,
# whose ranges are the network's subnets).
CLOUD_RANGE_NETWORK = "cloud_network"
# The range lies in address space of the network that none of its subnets uses.
CLOUD_RANGE_SPACE = "cloud_space"
CLOUD_RANGE_KINDS = (CLOUD_RANGE_NETWORK, CLOUD_RANGE_SPACE)
