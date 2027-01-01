"""Design checks: which traffic must pass and which must never pass
(docs/superpowers/specs/2026-12-30-design-checks-design.md, "Traffic").

Pure: it is handed the devices chosen, a path tracer built over the stored
data (``netcontrol.integrations.pathtrace.engine.Tracer``) and when each
device's route table and configuration were last read, and decides the
results. It reads nothing itself, adds no finding of its own to a trace, and
imports nothing from compliance or intended configuration.

What is judged, per kind:

* ``traffic_allowed``: the traffic passes from every network of the first
  side to every network of the second side, and its replies come back.
* ``traffic_denied``: the traffic never passes from a network of the first
  side to a network of the second side. It is judged on the request alone:
  traffic that arrives is a failure even when its replies are blocked.

A side is the networks that the devices of a selection hold on their
interfaces (chosen by tag, role, group or any other criterion of a
selection), narrowed to the interfaces of one zone, to the networks typed,
or both. One result per pair of networks, traced from the whole source
network at its device to the whole destination network at its device.

Every result names the devices of the path and the device that allows or
blocks the traffic. A trace that cannot be decided is ``not_read``, never a
pass: a rule set that was not collected, an end that could not be placed,
replies that were not traced, a path that ends at a link that is down now,
and a device of the path whose route table or configuration was read longer
ago than the check accepts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from netcontrol import design_links as dl
from netcontrol.integrations.pathtrace.model import (
    ALLOWED,
    BLOCKED,
    INVENTORY_ORG_REF,
    LINK,
    NAT,
    NOTE,
    OK,
    PARTIAL,
    ROUTE,
    UNKNOWN,
    UNREACHABLE,
    Network,
    net,
    verdict_of,
)
from netcontrol.integrations.pathtrace.sweep import traffic_text
from netcontrol.service_status import parse_utc

KINDS: tuple[str, ...] = ("traffic_allowed", "traffic_denied")
SUBJECT_KIND = "path"
# One trace a pair: beyond this many pairs a check is cut short.
MAX_PAIRS = 2000
# In a result's ``host_ids`` when its path crosses a device that is no
# inventory device: no account limited to some inventory groups may read
# that device, so the result, which names it, is not theirs to see.
OUTSIDE_INVENTORY = 0
# The rows of the subnet index that are a network on an interface of the
# device itself (a static route points at a network elsewhere).
_OWN_NETWORKS = ("svi", "connected")
# The stages of a hop that carry a flow without deciding whether it may pass.
_CARRYING = (ROUTE, LINK, NAT, NOTE)
_NO_NETWORK = "its networks are not known: no interface address, route table or configuration was collected"
_NOT_ON_MAP = "it is not on the map, so a trace has no place to start or end there"
_UNDECIDED = "The trace could not be decided"
_NAMED = 4

Result = dict[str, Any]
Difference = tuple[str, str]


def device_networks(tracer: Any) -> dict[int, list[dict[str, Any]]]:
    """The networks each inventory device holds on its own interfaces, as
    the tracer's subnet index lists them: host id -> ``{"cidr", "name",
    "zone", "port"}`` rows, with the zone and the name of the interface the
    device's forwarding block gives the network. A device with no collected
    network has no entry."""
    found: dict[int, list[dict[str, Any]]] = {}
    for row in tracer.subnets:
        if row.get("org_ref") != INVENTORY_ORG_REF or row.get("kind") not in _OWN_NETWORKS:
            continue
        network = net(row.get("cidr"))
        try:
            host_id = int(row.get("node_id"))
        except TypeError, ValueError:
            continue
        if network is None:
            continue
        found.setdefault(host_id, []).append(
            {"cidr": str(network), "name": str(row.get("name") or ""), "zone": "", "port": ""}
        )
    for host_id, rows in found.items():
        block = tracer.host_forwarding.get(host_id)
        interfaces: dict[str, dict] = {}
        for entry in (block.get("interfaces") if isinstance(block, dict) else None) or []:
            network = net(entry.get("cidr")) if isinstance(entry, dict) and entry.get("cidr") else None
            if network is not None:
                interfaces.setdefault(str(network), entry)
        for row in rows:
            entry = interfaces.get(row["cidr"]) or {}
            row["zone"], row["port"] = str(entry.get("zone") or ""), str(entry.get("name") or "")
    return found


def _narrowed(network: Network, prefixes: list[Network]) -> list[Network]:
    """What of ``network`` the typed ``prefixes`` keep: all of it when it is
    inside one (or none is typed), else each typed prefix inside it."""
    if not prefixes:
        return [network]
    same = [prefix for prefix in prefixes if prefix.version == network.version]
    if any(network.subnet_of(prefix) for prefix in same):  # type: ignore[arg-type]
        return [network]
    return [prefix for prefix in same if prefix.subnet_of(network)]  # type: ignore[arg-type]


def side(
    networks: Mapping[int, list[dict[str, Any]]], host_ids: Iterable[int], zone: str, typed: Iterable[str]
) -> list[dict[str, Any]]:
    """The networks of one side: those of the devices ``host_ids``, on an
    interface of ``zone`` when one is named, inside the ``typed`` networks
    when any is. Each ``{"host_id", "cidr", "zone", "port", "name"}``, once
    per device and network."""
    prefixes = [prefix for prefix in (net(each) for each in typed) if prefix is not None]
    wanted = zone.strip().lower()
    kept: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for host_id in host_ids:
        for row in networks.get(host_id, []):
            network = net(row["cidr"])
            if network is None or (wanted and row["zone"].lower() != wanted):
                continue
            for traced in _narrowed(network, prefixes):
                if (host_id, str(traced)) not in seen:
                    seen.add((host_id, str(traced)))
                    kept.append({**row, "host_id": host_id, "cidr": str(traced)})
    return kept


def pairs(
    sources: list[dict[str, Any]], destinations: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Every source network with every destination network of its IP family
    that shares no address with it."""
    found = []
    for source in sources:
        network = net(source["cidr"])
        for destination in destinations:
            target = net(destination["cidr"])
            if network is None or target is None or network.version != target.version or network.overlaps(target):
                continue
            found.append((source, destination))
    return found


class _Readings(dl.Readings):
    """The link readings, with when each device's route table and
    configuration were last read (``read_at``: host id -> what -> when)."""

    def __init__(self, data: dict[str, Any], now: datetime, max_age_hours: int) -> None:
        super().__init__(data, now, max_age_hours)
        self.read_at: dict[int, dict[str, Any]] = data.get("read_at") or {}

    def age(self, host_id: int) -> tuple[Any, str]:
        """``(the oldest reading a trace over the device rests on, why it is
        not accepted)``. A device with neither a route table nor a
        configuration has no time: the trace itself says what is not known
        there."""
        times = [(what, at) for what, at in (self.read_at.get(host_id) or {}).items() if at]
        stale = [f"its {what} was {old}" for what, at in times for old in [self.too_old(at)] if old]
        oldest = min((at for _what, at in times), key=lambda at: parse_utc(at) or self.now, default=None)
        return oldest, "; ".join(stale)

    def end(self, host_id: int, value: Any, reason: str = "", port: str = "") -> dict[str, Any]:
        at, old = self.age(host_id)
        return dl.end_of(self, {"host_id": int(host_id), "port": port}, value, at, reason or old)


def _host_of(tracer: Any, node: Any) -> int | None:
    """The inventory device a node of the map is, if it is one."""
    if isinstance(node, int) and not isinstance(node, bool):
        return node
    for org_ref, node_id, _provider in tracer.refs_of.get(node, []):
        if org_ref == INVENTORY_ORG_REF:
            try:
                return int(node_id)
            except TypeError, ValueError:
                return None
    return None


def _hops(trace: dict[str, Any]) -> list[dict]:
    """Every hop of a trace: the request, the replies and the equal-cost
    paths beside them."""
    found: list[dict] = []
    for direction in (trace.get("request") or {}, trace.get("reply") or {}):
        found.extend(direction.get("hops") or [])
        for other in direction.get("paths") or []:
            found.extend(other.get("hops") or [])
    return found


def _labels(direction: dict[str, Any]) -> str:
    return " → ".join(str(hop.get("label") or "") for hop in direction.get("hops") or [])


def _deciding(direction: dict[str, Any]) -> tuple[str, str, str]:
    """``(device, "<where>: <text>", stage)`` of the item that decided a
    direction that is not allowed; empty when no item did."""
    _verdict, hop, item = verdict_of(direction.get("hops") or [])
    if hop is None or item is None:
        return "", "", ""
    where, text = str(item.get("where") or ""), str(item.get("text") or "")
    return str(hop.get("label") or ""), f"{where}: {text}" if where else text, str(item.get("stage") or "")


def _allowing(direction: dict[str, Any]) -> str:
    """The devices of a direction whose rules let the flow through, each
    with the rule sets that did."""
    named: list[str] = []
    for hop in direction.get("hops") or []:
        sets = list(
            dict.fromkeys(
                str(item.get("where") or "")
                for item in hop.get("items") or []
                if item.get("status") == OK and item.get("stage") not in _CARRYING and item.get("where")
            )
        )
        if sets:
            named.append(f"{hop.get('label')} ({', '.join(sets[:_NAMED])})")
    if not named:
        return "no device of the path filters it"
    more = f" and {len(named) - _NAMED} more" if len(named) > _NAMED else ""
    return "allowed by " + ", ".join(named[:_NAMED]) + more


def _not_checked(direction: dict[str, Any]) -> str:
    """What the trace says it did not check on the way, as it says it."""
    _before, found, after = str(direction.get("summary") or "").partition(" Not checked: ")
    return f" Not checked: {after.split('.')[0]}." if found else ""


def _stopped(flow: str, direction: dict[str, Any], verdict: str, replies: bool) -> tuple[str, str]:
    """``(difference key, text)`` of a direction that does not get through."""
    device, why, _stage = _deciding(direction)
    what = f"The replies of {flow}" if replies else flow
    verb = "do" if replies else "does"
    if verdict == UNREACHABLE:
        return f"no_path:{device}", f"{what} {verb} not pass: no path at {device} ({why})"
    return f"blocked:{device}", f"{what} {verb} not pass: {device} blocks it ({why})"


def _must_pass(flow: str, trace: dict[str, Any]) -> tuple[list[Difference], str, list[str]]:
    """``(differences, what a pass says, why it is not decided)`` of traffic
    that must pass, from its trace."""
    request, reply = trace.get("request") or {}, trace.get("reply") or {}
    verdict = trace.get("verdict") or UNKNOWN
    if not trace.get("applies", True) or verdict == UNKNOWN:
        return [], "", [str(trace.get("summary") or _UNDECIDED)]
    if verdict == ALLOWED:
        if not reply.get("hops"):
            return [], "", [f"The replies of {flow} were not decided: {reply.get('summary') or _UNDECIDED}"]
        return [], f"{flow} passes: {_labels(request)}; {_allowing(request)}.{_not_checked(request)}", []
    if verdict == PARTIAL:
        return [(f"in_part:{_labels(request)}", f"{flow} passes only in part: {trace.get('summary') or ''}")], "", []
    replies = request.get("verdict") != verdict
    return [_stopped(flow, reply if replies else request, verdict, replies)], "", []


def _must_not_pass(flow: str, trace: dict[str, Any]) -> tuple[list[Difference], str, list[str]]:
    """``(differences, what a pass says, why it is not decided)`` of traffic
    that must never pass, from the request of its trace."""
    request = trace.get("request") or {}
    verdict = request.get("verdict") or UNKNOWN
    if not trace.get("applies", True) or not request.get("hops") or verdict == UNKNOWN:
        why = request.get("summary") if request.get("hops") else trace.get("summary")
        return [], "", [str(why or _UNDECIDED)]
    path = _labels(request)
    if verdict == ALLOWED:
        return [(f"passes:{path}", f"{flow} passes: {path}; {_allowing(request)}")], "", []
    if verdict == PARTIAL:
        return [(f"in_part:{path}", f"{flow} passes in part: {request.get('summary') or ''}")], "", []
    device, why, stage = _deciding(request)
    if " not followed." in str(request.get("summary") or ""):
        # Every path walked stops it, and there are more than were walked.
        return [], "", [f"{flow} has more equal-cost paths than were followed: {request.get('summary')}"]
    if verdict == UNREACHABLE and stage == LINK:
        # Nothing forbids it: the way is down now, and what is past it was not walked.
        return [], "", [f"{flow} stops at {device}, where the way on is down now ({why}): what forbids it is not known"]
    _key, text = _stopped(flow, request, verdict, False)
    return [], text, []


def _path(tracer: Any, direction: dict[str, Any]) -> list[dict[str, Any]]:
    """The hops of a direction as a result keeps them."""
    kept = []
    for hop in direction.get("hops") or []:
        decided = next((i for i in hop.get("items") or [] if i.get("status") in (BLOCKED, UNKNOWN, PARTIAL)), None)
        kept.append(
            {
                "device": str(hop.get("label") or ""),
                "host_id": _host_of(tracer, hop.get("node")),
                "in": str(hop.get("in") or ""),
                "out": str(hop.get("out") or ""),
                "status": str(hop.get("status") or ""),
                "decided": f"{decided.get('where') or ''}: {decided.get('text') or ''}".strip(": ") if decided else "",
            }
        )
    return kept


def _judge(
    kind: str,
    tracer: Any,
    readings: _Readings,
    source: dict[str, Any],
    destination: dict[str, Any],
    protocol: str,
    port: int | None,
) -> Result:
    """The result of one pair of networks."""
    first, second = int(source["host_id"]), int(destination["host_id"])
    flow = (
        f"{traffic_text(protocol, port)} from {source['cidr']} on {readings.name(first)} "
        f"to {destination['cidr']} on {readings.name(second)}"
    )
    nodes = [tracer.graph_of.get((INVENTORY_ORG_REF, str(host_id))) for host_id in (first, second)]
    ends = [
        readings.end(
            host_id,
            {"role": role, "network": row["cidr"], "zone": row["zone"]},
            "" if node is not None else _NOT_ON_MAP,
            row["port"],
        )
        for role, host_id, row, node in (
            ("source", first, source, nodes[0]),
            ("destination", second, destination, nodes[1]),
        )
    ]
    notes: list[str] = []
    differences: list[Difference] = []
    passed = ""
    trace: dict[str, Any] = {}
    outside = False
    if None not in nodes:
        try:
            trace = tracer.trace(
                source["cidr"],
                destination["cidr"],
                source_node=nodes[0],
                destination_node=nodes[1],
                protocol=protocol,
                port=port,
                place_user=False,
            )
        except ValueError as exc:
            # The tracer's own words for a flow it refuses: written for the user.
            notes.append(str(exc))
    if trace:
        judge = _must_pass if kind == "traffic_allowed" else _must_not_pass
        differences, passed, undecided = judge(flow, trace)
        notes.extend(undecided)
        # Every device the trace walked must have been read recently enough.
        on_path: dict[int, None] = {}
        stale_sources: dict[str, None] = {}
        for hop in _hops(trace):
            host_id = _host_of(tracer, hop.get("node"))
            if host_id is not None:
                on_path.setdefault(host_id)
                continue
            outside = True
            for org_ref, _node_id, _provider in tracer.refs_of.get(hop.get("node"), []):
                at = (tracer.snapshots.get(org_ref) or {}).get("generated_at")
                old = readings.too_old(at) if at else ""
                if old:
                    stale_sources.setdefault(f"{hop.get('label')}: its source was {old}")
        ends.extend(readings.end(host_id, {"role": "hop"}) for host_id in on_path if host_id not in (first, second))
        notes.extend(stale_sources)
    missing = bool(notes) or any(end["reason"] for end in ends)
    # A failure rests on the same readings as a pass: none is decided from a trace that is not.
    result = dl.decided(
        {"key": f"{first}:{source['cidr']}>{second}:{destination['cidr']}"},
        ends,
        [] if missing else differences,
        passed,
        kind=SUBJECT_KIND,
        notes=notes,
    )
    if outside:
        result["host_ids"] = sorted({*result["host_ids"], OUTSIDE_INVENTORY})
    result["values"].update(
        {
            "traffic": traffic_text(protocol, port),
            "verdict": str(trace.get("verdict") or ""),
            "path": _path(tracer, trace.get("request") or {}),
            "reply_path": _path(tracer, trace.get("reply") or {}),
        }
    )
    return result


def evaluate(
    kind: str,
    params: dict[str, Any],
    selections: Mapping[str, Iterable[int] | None],
    data: dict[str, Any],
    tracer: Any,
    *,
    now: datetime,
    max_age_hours: int,
) -> tuple[list[Result], bool]:
    """The results of a traffic check, and whether pairs were left out as
    beyond ``MAX_PAIRS``. ``selections``: ``first`` (the devices that hold
    the networks the traffic comes from) and ``second`` (those that hold the
    networks it goes to), as host ids. ``data``: ``hosts`` (id -> row) and
    ``read_at`` (host id -> ``{"route table": when, "configuration":
    when}``). ``tracer``: the path tracer over the stored data. A chosen
    device with no collected network has a result of its own (*not read*).
    Raises ``KeyError`` for a kind that is not about traffic."""
    if kind not in KINDS:
        raise KeyError(kind)
    readings = _Readings(data, now, max_age_hours)
    chosen = {name: sorted({int(host_id) for host_id in selections.get(name) or ()}) for name in ("first", "second")}
    networks = device_networks(tracer)
    sources = side(networks, chosen["first"], params.get("from_zone") or "", params.get("from_networks") or [])
    destinations = side(networks, chosen["second"], params.get("to_zone") or "", params.get("to_networks") or [])
    found = pairs(sources, destinations)
    protocol, port = str(params.get("protocol") or ""), params.get("port")
    results = [
        _judge(kind, tracer, readings, source, destination, protocol, port) for source, destination in found[:MAX_PAIRS]
    ]
    for host_id in sorted({*chosen["first"], *chosen["second"]}):
        if host_id not in networks:
            results.append(
                dl.decided(
                    {"key": f"device:{host_id}"}, [readings.end(host_id, None, _NO_NETWORK)], [], "", kind="device"
                )
            )
    return results, len(found) > MAX_PAIRS
