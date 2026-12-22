"""Which policy-based route a device applies to a flow, before its route table.

An inventory device's configuration binds a route-map to an interface (``ip
policy route-map NAME``, ASA ``policy-route route-map NAME``). The
forwarding block carries each binding in ``policy_routes``::

    {"interface": "Vlan10", "map": "TO-PROXY", "entries": [
        {"sequence": 10, "action": "permit",
         "match": [{"name": "WEB", "rules": [...] or None}],
         "unresolved": [], "next_hops": ["10.0.0.9"], "default_next_hops": [],
         "interface": "", "default_interface": "", "vrf": None,
         "recursive": False, "load_share": False, "tracks": [],
         "set_unresolved": []}]}

``rules`` are the access list's entries as forwarding rules (``None``: the
list is not defined, or not read). Entries are tried in order, as the
device does: the first that matches decides. A ``permit`` entry with a
``set`` sends the flow where it says; a ``deny`` entry, one that sets
nothing, or no match leaves the flow to the route table. An entry without a
match matches everything.

Matching is three-valued (``model``): an entry that holds only part of the
traffic asked about, or that also matches on something Plexus cannot
evaluate, is said (``partial``, ``unknown``) and the next entry is tried.

Pure (no I/O), standard library only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from netcontrol.integrations.pathtrace.model import (
    FULL,
    INFO,
    NONE,
    PART,
    PARTIAL,
    UNKNOWN,
    cover,
    dst_cover,
    ports_match,
    protocol_match,
)


@dataclass
class Decision:
    """``entry``: the one that sends the flow on; ``None``: the route table
    decides. ``notes``: ``(status, where, text)`` of what was found."""

    entry: dict | None = None
    notes: list[tuple[str, str, str]] = field(default_factory=list)


def where_of(policy: dict, entry: dict) -> str:
    return f"Route-map {policy.get('map')} {entry.get('sequence')}"


def _acl(rules: list[dict], flow: Any, reply: bool) -> tuple[int, list[str]]:
    """How much of the flow an access list permits, and what keeps that from
    being decided."""
    part_allow = part_deny = decided = False
    pending: list[tuple[bool, list[str]]] = []
    for rule in rules:
        if not rule.get("enabled", True):
            continue
        # ``established`` entries hold TCP replies only, never a request.
        if rule.get("established") and not (reply and flow.protocol in ("tcp", "")):
            continue
        found = min(
            cover(rule.get("src"), flow.src),
            dst_cover(rule.get("dst"), flow.dst, bool(flow.dst_unknown)),
            protocol_match(rule.get("protocol"), flow.protocol),
            ports_match(rule.get("src_ports"), flow.src_ports),
            ports_match(rule.get("dst_ports"), flow.dst_ports),
        )
        if found == NONE:
            continue
        allow = rule.get("action") == "allow"
        reasons = [str(u) for u in rule.get("unresolved") or []]
        if reasons:
            pending.append((allow, reasons))
        elif found == PART:
            part_allow, part_deny = part_allow or allow, part_deny or not allow
        else:
            decided = allow
            break
    why = [text for allow, reasons in pending if allow != decided for text in reasons]
    if decided:
        return (PART if part_deny else FULL), why
    return (PART if part_allow else NONE), why


def _matches(entry: dict, flow: Any, reply: bool) -> tuple[int, list[str]]:
    """How much of the flow an entry matches, and what is not decided: any
    one of its access lists, and everything else it matches on."""
    also = [str(u) for u in entry.get("unresolved") or []]
    lists = entry.get("match") or []
    if not lists:
        return FULL, also
    best, why = NONE, []
    for acl in lists:
        rules = acl.get("rules")
        if rules is None:
            why.append(f"access list {acl.get('name')} (not defined, or not read)")
            continue
        found, reasons = _acl(rules, flow, reply)
        if found == FULL and not reasons:
            return FULL, also
        best = max(best, found)
        why += reasons
    if best == NONE and not why:
        return NONE, []
    return best, why + also


def _sends(entry: dict) -> str:
    """Where an entry sends what it matches, ``""`` when it sets nothing
    that changes the way."""
    if entry.get("vrf") is not None:
        return f"looked up in VRF {entry['vrf'] or 'global'}"
    if entry.get("next_hops"):
        return f"sent to {', '.join(entry['next_hops'])}"
    if entry.get("interface"):
        return f"sent out of {entry['interface']}"
    if entry.get("default_next_hops") or entry.get("default_interface"):
        to = ", ".join(entry.get("default_next_hops") or [entry.get("default_interface")])
        return f"sent to {to} when only a default route covers it"
    if entry.get("set_unresolved"):
        return f"handled by set {', '.join(entry['set_unresolved'])}, which Plexus cannot evaluate"
    return ""


def decide(policy: dict, flow: Any, reply: bool) -> Decision:
    """What the route-map bound to the interface the flow came in on does."""
    result = Decision()
    excluded = False
    for entry in policy.get("entries") or []:
        where = where_of(policy, entry)
        found, why = _matches(entry, flow, reply)
        if found == NONE and not why:
            continue
        sends = _sends(entry) if entry.get("action") == "permit" else ""
        if why:
            text = f"May match: it also matches on {', '.join(why)}, which Plexus cannot evaluate."
            then = f" What it matches is {sends}." if sends else " What it matches is left to the route table."
            result.notes.append((UNKNOWN, where, text + then))
            continue
        if found == PART:
            if sends:
                result.notes.append((PARTIAL, where, f"Part of the traffic matches and is {sends}."))
            else:
                excluded = True
            continue
        if not sends:
            result.notes.append((INFO, where, "Matches and leaves the flow to the route table."))
            return result
        if sends.startswith("handled by"):
            result.notes.append((UNKNOWN, where, f"Matches: the flow is {sends}."))
            return result
        if excluded:
            text = "An earlier entry leaves part of the traffic to the route table."
            result.notes.append((PARTIAL, where, text))
        result.entry = entry
        return result
    if not result.notes:
        name = f"Route-map {policy.get('map')}"
        result.notes.append((INFO, name, "No entry matches: the route table decides."))
    return result
