"""What a simulated failure affects: the saved paths that change, the
services with their SLA targets, the sites and the devices that could no
longer be reached, each with its state now (``before``) and with the failure
(``after``). ``netcontrol.routes.failure_simulation`` loads the rows and
serves the report; the path of one flow is ``pathtrace.failure``.

Pure logic, no database and no I/O.

- ``site_failures`` / ``circuit_failures``: a site or a circuit as the
  devices and interfaces that belong to it, failed as one pick.
- ``reach``: the devices that are down and those that lose every link of
  the map to the rest of it (``Reach``).
- ``device_rows``, ``site_rows``, ``service_rows``, ``path_row``: one list
  each. A service is judged by its own rule (``service_status``): a member
  in a redundancy group has a backup, a member without one is required.
- ``LEFT_OUT_*``: what a caller is told when something is not listed.

A caller limited to some inventory groups is given a map without the
devices it cannot read. On such a map a device that loses every link shown
may still have one that is not shown, so it is listed as ``unknown``, never
as ``unreachable`` (``certain`` false).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from netcontrol.integrations.pathtrace import failure
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.model import interface_key, net
from netcontrol.service_status import service_status

__all__ = [
    "CUT_OFF",
    "ENDS_AT_FAILED",
    "LEFT_OUT_HIDDEN",
    "LEFT_OUT_LINKS",
    "LEFT_OUT_PATHS",
    "LEFT_OUT_SERVICES",
    "LEFT_OUT_TIME",
    "Reach",
    "circuit_failures",
    "cut_off_pieces",
    "device_rows",
    "path_row",
    "path_skipped",
    "reach",
    "service_rows",
    "site_failures",
    "site_rows",
    "unsimulated",
]

UP, DOWN, DEGRADED, UNKNOWN, UNREACHABLE = "up", "down", "degraded", "unknown", "unreachable"
WORKING_SERVICE = (UP, DEGRADED)
ENDS_AT_FAILED = "ends_at_failed"
CUT_OFF = (
    "A device is listed as unreachable when no link of the map joins it any longer to most of the devices "
    "it reached before. Whether Plexus itself still reaches it depends on where Plexus stands, which the map "
    "does not hold."
)
LEFT_OUT_PATHS = "Saved paths are not checked: they cover the whole map, and you can read a part of it."
LEFT_OUT_HIDDEN = (
    "Only devices, sites and services you can read are listed. What the failure does to anything else is not shown."
)
LEFT_OUT_LINKS = (
    "A device that loses every link you can see is listed as unknown, not as unreachable: "
    "it may have a link you cannot see."
)
LEFT_OUT_SERVICES = "Services are not listed: your account has no access to Monitoring."
LEFT_OUT_TIME = "The time limit was reached: the saved paths not checked are listed as unknown."


# ── Sites and circuits as picks ──────────────────────────────────────────────


def site_failures(
    site: Mapping[str, Any], host_ids: Iterable[int], terminations: Iterable[Mapping[str, Any]], on_map: set[Any]
) -> list[failure.Failure]:
    """A site as one pick: every device placed at it (``host_ids``) and the
    interface of every circuit termination at it that lands on a device
    placed elsewhere. Only what is on the map (``on_map``: its node ids) can
    be failed. Raises ``failure.PickError`` when nothing is: a site tied to
    nothing is refused, never answered with "nothing is affected"."""
    name = str(site.get("name") or site.get("id"))
    origin = (failure.SITE, int(site["id"]), name)
    hosts = sorted({int(h) for h in host_ids})
    picks = [failure.Failure(failure.DEVICE, node=host, origin=origin) for host in hosts if host in on_map]
    seen: set[tuple[int, str]] = set()
    for end in terminations:
        host, port = end.get("host_id"), str(end.get("interface_name") or "").strip()
        if end.get("site_id") is None or int(end["site_id"]) != origin[1] or host is None or not port:
            continue
        key = (int(host), interface_key(port))
        if int(host) in hosts or int(host) not in on_map or key in seen:
            continue
        seen.add(key)
        picks.append(failure.Failure(failure.INTERFACE, node=int(host), interface=port, origin=origin))
    if not picks:
        raise failure.PickError(f"Nothing on the map is tied to site {name}: place a device that is on the map at it.")
    return picks


def circuit_failures(circuit: Mapping[str, Any], on_map: set[Any]) -> list[failure.Failure]:
    """A circuit as one pick: the interface each of its terminations names
    on a device of the map. Raises ``failure.PickError`` when none does."""
    name = str(circuit.get("cid") or circuit.get("id"))
    origin = (failure.CIRCUIT, int(circuit["id"]), name)
    picks: list[failure.Failure] = []
    seen: set[tuple[int, str]] = set()
    for end in circuit.get("terminations") or []:
        host, port = end.get("host_id"), str(end.get("interface_name") or "").strip()
        if host is None or not port or int(host) not in on_map:
            continue
        key = (int(host), interface_key(port))
        if key not in seen:
            seen.add(key)
            picks.append(failure.Failure(failure.INTERFACE, node=int(host), interface=port, origin=origin))
    if not picks:
        raise failure.PickError(
            f"Nothing on the map is tied to circuit {name}: give a termination a device and an interface."
        )
    return picks


# ── What is down, and what is cut off ────────────────────────────────────────


@dataclass
class Reach:
    """What a failure takes away on the map: the devices that are down
    (``failed``), the devices no link joins to the rest any longer
    (``cut_off``: node -> how many of the devices it reached before it has
    lost), and per device the ``interface_key`` of each interface that goes
    down (``ports``). ``certain``: the map is whole, so a device with no
    link left is unreachable; false for a caller who sees a part of it."""

    failed: set[Any] = field(default_factory=set)
    cut_off: dict[Any, int] = field(default_factory=dict)
    ports: dict[Any, set[str]] = field(default_factory=dict)
    certain: bool = True

    def state(self, node: Any) -> str:
        """``down``, ``unreachable``, ``unknown`` (cut off on a map that is
        not whole) or ``""`` for a device the failure does not take away."""
        if node in self.failed:
            return DOWN
        if node in self.cut_off:
            return UNREACHABLE if self.certain else UNKNOWN
        return ""


def _parts(nodes: Iterable[Any], links: Iterable[tuple[Any, Any]]) -> list[set[Any]]:
    """The groups of ``nodes`` that ``links`` join."""
    parent: dict[Any, Any] = {node: node for node in nodes}

    def root(node: Any) -> Any:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for a, b in links:
        if a in parent and b in parent:
            parent[root(a)] = root(b)
    groups: dict[Any, set[Any]] = {}
    for node in parent:
        groups.setdefault(root(node), set()).add(node)
    return list(groups.values())


def reach(graph: Mapping[str, Any], tracer: failure.FailureTracer, *, certain: bool = True) -> Reach:
    """The ``Reach`` of the failure ``tracer`` applies to ``graph``.

    The devices a link that is up now joins form a group. With the failed
    devices and links gone a group may fall apart: the part that holds more
    devices than any other is the rest of the network, and the devices of
    every other part are cut off from it. Two largest parts of the same size
    are each cut off from the other. A link that is down now joins nothing,
    before or after."""
    failed, cut, ports = tracer.removed()
    nodes = [n["id"] for n in graph.get("nodes") or [] if isinstance(n, dict) and "id" in n]
    live = [e for e in graph.get("edges") or [] if isinstance(e, dict) and not Tracer._down(e)]
    before = _parts(nodes, ((e.get("from"), e.get("to")) for e in live))
    left = [node for node in nodes if node not in failed]
    kept = ((e.get("from"), e.get("to")) for e in live if str(e.get("id")) not in cut)
    after = {node: part for part in _parts(left, kept) for node in part}
    found = Reach(failed=set(failed), ports=ports, certain=certain)
    for group in before:
        pieces = list({id(piece): piece for node in group if (piece := after.get(node)) is not None}.values())
        found.cut_off.update(cut_off_pieces(pieces, len(group - failed)))
    return found


def cut_off_pieces(pieces: list[set[Any]], standing: int) -> dict[Any, int]:
    """The devices cut off when a group of ``standing`` devices that are
    still up falls into ``pieces``: device -> how many of the others it has
    lost. The largest piece is the rest of the network and loses nothing;
    two largest pieces of the same size are each cut off from the other."""
    if len(pieces) < 2:
        return {}
    sizes = sorted((len(piece) for piece in pieces), reverse=True)
    rest = sizes[0] if sizes[0] > sizes[1] else None
    return {node: standing - len(piece) for piece in pieces if rest is None or len(piece) != rest for node in piece}


# ── Devices ──────────────────────────────────────────────────────────────────


def _host_state(states: Mapping[int, str], node: Any) -> str:
    state = states.get(node) if isinstance(node, int) else None
    return state if state in (UP, DOWN) else UNKNOWN


def device_rows(graph: Mapping[str, Any], found: Reach, states: Mapping[int, str]) -> list[dict[str, Any]]:
    """The devices that are down or cut off with the failure: ``before`` is
    the host's stored availability state (``unknown`` for a device that is
    not polled), ``after`` is ``down``, ``unreachable`` or ``unknown``."""
    rows = []
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or not (after := found.state(node.get("id"))):
            continue
        gid = node["id"]
        if after == DOWN:
            reason = "It is failed."
        else:
            lost = found.cut_off[gid]
            reason = f"No link on the map joins it any longer to {lost} of the devices it reached before."
            if after == UNKNOWN:
                reason = "No link you can see joins it to the other devices any longer; it may have one you cannot see."
        rows.append(
            {
                "node": gid,
                "host_id": gid if isinstance(gid, int) and node.get("in_inventory", True) else None,
                "label": str(node.get("label") or gid),
                "before": _host_state(states, gid),
                "after": after,
                "reason": reason,
            }
        )
    return sorted(rows, key=lambda row: (row["after"] != DOWN, row["label"].lower(), str(row["node"])))


# ── Sites ────────────────────────────────────────────────────────────────────


def _site_state(total: int, down: int, unknown: int) -> str:
    if total and down == total:
        return DOWN
    if unknown:
        return UNKNOWN
    return DEGRADED if down else UP


def site_rows(
    sites: Iterable[Mapping[str, Any]],
    members: Iterable[Mapping[str, Any]],
    found: Reach,
    states: Mapping[int, str],
    failed_sites: Iterable[int] = (),
) -> list[dict[str, Any]]:
    """The sites the failure changes. ``members``: ``site_id`` and
    ``host_id`` of each device placed at a site. A site's state is ``up``
    (no device of it down), ``degraded`` (some), ``down`` (all) or, for
    ``after``, ``unknown`` (a device of it may or may not be reached).
    ``failed_sites``: the sites failed as a whole (``failed`` true)."""
    names = {int(site["id"]): str(site.get("name") or site["id"]) for site in sites}
    hosts: dict[int, set[int]] = {}
    for member in members:
        if member.get("site_id") is not None and int(member["site_id"]) in names:
            hosts.setdefault(int(member["site_id"]), set()).add(int(member["host_id"]))
    whole = {int(site) for site in failed_sites}
    rows = []
    for site_id, mine in hosts.items():
        was_down = {host for host in mine if states.get(host) == DOWN}
        after = {host: found.state(host) for host in mine}
        if not any(after.values()) and site_id not in whole:
            continue
        down = {host for host in mine if host in was_down or after[host] in (DOWN, UNREACHABLE)}
        unsure = {host for host in mine if after[host] == UNKNOWN and host not in down}
        before = {"state": _site_state(len(mine), len(was_down), 0), "devices_down": len(was_down)}
        now = {"state": _site_state(len(mine), len(down), len(unsure)), "devices_down": len(down)}
        if unsure:
            now["devices_unknown"] = len(unsure)
        rows.append(
            {
                "id": site_id,
                "name": names[site_id],
                "devices": len(mine),
                "failed": site_id in whole,
                "before": before,
                "after": now,
            }
        )
    return sorted(rows, key=lambda row: (row["name"].lower(), row["id"]))


# ── Services ─────────────────────────────────────────────────────────────────


def _member_label(member: Mapping[str, Any]) -> str:
    if member.get("member_type") == "probe":
        return str(member.get("probe_name") or f"probe {member.get('probe_id')}")
    host = str(member.get("hostname") or f"host {member.get('host_id')}")
    return f"{host} {member['if_name']}" if member.get("member_type") == "interface" else host


def _member_after(member: Mapping[str, Any], found: Reach) -> tuple[str, str]:
    """``(state, why)`` of a member with the failure; ``("", "")`` for one
    the failure leaves as it is."""
    kind = member.get("member_type")
    host = member.get("probe_host_id") if kind == "probe" else member.get("host_id")
    taken = found.state(int(host)) if host is not None else ""
    if kind == "probe":
        if not taken:
            return "", ""
        return UNKNOWN, "The device it is tied to would be down or cut off: what the probe then reads is not predicted."
    if taken == DOWN:
        return DOWN, "Its device is failed."
    if taken == UNREACHABLE:
        return DOWN, "Its device is cut off from the rest of the map."
    if kind == "interface" and host is not None:
        if interface_key(str(member.get("if_name") or "")) in found.ports.get(int(host), set()):
            return DOWN, "The interface goes down."
    if taken == UNKNOWN:
        return UNKNOWN, "Its device loses every link you can see; it may have one you cannot see."
    return "", ""


def _known(state: Any) -> str:
    return state if state in (UP, DOWN) else UNKNOWN


def _backup(members: list[dict[str, Any]], status: str) -> str:
    """How the members that go down bear on the service, in a sentence."""
    lost = [m for m in members if m["after"] == DOWN and m["before"] != DOWN]
    if not lost:
        return "What its members would report is not known."
    required = [m["label"] for m in lost if not m["group"]]
    if required:
        return f"No backup: {', '.join(required)} is required and has no redundancy group."
    groups = ", ".join(dict.fromkeys(m["group"] for m in lost))
    if status == DOWN:
        return f"No backup is left: every member of {groups} is down."
    return f"A backup takes over: another member of {groups} is still up."


def service_rows(
    services: Iterable[Mapping[str, Any]], found: Reach, *, include_unavailable: bool = False
) -> list[dict[str, Any]]:
    """The services with a member the failure changes. ``before``: the
    status the last evaluation stored; ``after``: the status by the service
    rule with those members down. A member the failure leaves undecided is
    tried both ways, and the service is ``unknown`` when they disagree.
    ``sla``: its targets; ``sla_at_risk``: it would be down, and time down
    counts against an uptime target it has. The single point check also
    needs an unavailable service when the affected member is already down,
    and tries missing readings both ways: only a service that still works
    in the worst case proves there is a backup. A service that a missing
    reading may already have taken down (its stored status counts an unread
    member as no loss) shows neither: every member the failure touches is
    kept and ``after`` is ``unknown``."""
    rows = []
    for service in services:
        if not service.get("enabled"):
            continue
        baseline = str(service.get("status") or UNKNOWN)
        listed = service.get("members") or []
        # With each missing reading counted as down, does the service work now?
        may_be_out = include_unavailable and (
            service_status((UP if m.get("state") == UP else DOWN, str(m.get("group_name") or "")) for m in listed)
            not in WORKING_SERVICE
        )
        keep_unchanged = include_unavailable and (baseline not in WORKING_SERVICE or may_be_out)
        members: list[dict[str, Any]] = []
        worst: list[tuple[str, str]] = []
        best: list[tuple[str, str]] = []
        for member in listed:
            group, before = str(member.get("group_name") or ""), _known(member.get("state"))
            after, why = _member_after(member, found)
            if include_unavailable and before == UNKNOWN:
                # service_status calls (down, unknown) degraded even when
                # the unread member is the group's only possible backup.
                worst.append((DOWN, group))
                best.append((DOWN if after == DOWN else UP, group))
            else:
                worst.append((DOWN if after else before, group))
                best.append((before if after in ("", UNKNOWN) else after, group))
            if after and (after != before or keep_unchanged or (include_unavailable and after == UNKNOWN)):
                members.append(
                    {
                        "type": member.get("member_type"),
                        "label": _member_label(member),
                        "group": group,
                        "before": before,
                        "after": after,
                        "reason": why,
                    }
                )
        if not members:
            continue
        low, high = service_status(worst), service_status(best)
        both_work = low in WORKING_SERVICE and high in WORKING_SERVICE
        status = low if low == high or (include_unavailable and both_work) else UNKNOWN
        if may_be_out:
            status = UNKNOWN
        sla = dict(service.get("sla") or {})
        target = sla.get("uptime_target_pct")
        summary = (
            "It is not known whether a backup would take over."
            if include_unavailable and status == UNKNOWN
            else _backup(members, status)
        )
        at_risk = status == DOWN and target is not None
        if at_risk:
            summary += f" Time down counts against its uptime target of {target:g}% over {sla.get('window_days')} days."
        rows.append(
            {
                "id": int(service["id"]),
                "name": str(service.get("name") or ""),
                "before": baseline,
                "after": status,
                "summary": summary,
                "sla": sla,
                "sla_at_risk": at_risk,
                "members": members,
            }
        )
    rank = {DOWN: 0, UNKNOWN: 1, DEGRADED: 2, UP: 3}
    return sorted(rows, key=lambda row: (rank.get(row["after"], 1), row["name"].lower(), row["id"]))


# ── Saved paths ──────────────────────────────────────────────────────────────


def _flow(path: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": int(path["id"]),
        "name": str(path.get("name") or ""),
        "source": str(path.get("source") or ""),
        "destination": str(path.get("destination_app") or path.get("destination") or ""),
        "protocol": str(path.get("protocol") or ""),
        "port": path.get("port"),
    }


def unsimulated(path: Mapping[str, Any]) -> str:
    """Why a saved path cannot be simulated (``""``: it can): the simulation
    takes two IPv4 ends and no application or user."""
    if path.get("destination_app"):
        return "It asks about an application, which the simulation does not take."
    if path.get("source_user"):
        return "It asks about a user, which the simulation does not take."
    ends = (net(path.get("source")), net(path.get("destination")))
    if any(end is None or end.version != 4 for end in ends):
        return "The simulation takes an IPv4 address or network for each end."
    return ""


def path_skipped(path: Mapping[str, Any], why: str) -> dict[str, Any]:
    """The row of a saved path that was not simulated: ``unknown``, with why."""
    return {
        **_flow(path),
        "before": None,
        "after": failure.UNDECIDED,
        "label": failure.RESULTS[failure.UNDECIDED],
        "summary": f"Not checked. {why}",
        "checked": False,
        "rules": [],
    }


def _drawn(trace: Mapping[str, Any] | None) -> dict[str, list[Any]]:
    """The devices and links of the map a trace passes, request and replies,
    every equal-cost path included: what a screen draws for it."""
    nodes: dict[Any, None] = {}
    edges: dict[Any, None] = {}
    for name in ("request", "reply"):
        direction = (trace or {}).get(name) or {}
        for walk in (direction, *(direction.get("paths") or [])):
            for hop in walk.get("hops") or []:
                if hop.get("node") is not None:
                    nodes[hop["node"]] = None
                if hop.get("edge") is not None:
                    edges[hop["edge"]] = None
    return {"nodes": list(nodes), "edges": list(edges)}


def path_row(path: Mapping[str, Any], result: Mapping[str, Any], failed: set[Any]) -> dict[str, Any] | None:
    """The row of a saved path from its simulation (``failure.simulate``);
    ``None`` for one the failure does not affect. ``before`` is the verdict
    of the trace now, ``after`` the result. A path that starts or ends at a
    failed device (``failed``) is ``ends_at_failed``: its end is gone, so it
    is not counted as a broken path. ``map`` holds the devices and links the
    path passes now (``present``) and with the failure (``simulated``)."""
    if result.get("result") == failure.NOT_AFFECTED:
        return None
    present = result.get("present") or {}
    hops = (present.get("request") or {}).get("hops") or []
    row = {
        **_flow(path),
        "before": present.get("verdict"),
        "after": result.get("result"),
        "label": result.get("label"),
        "summary": result.get("summary"),
        "checked": True,
        "rules": list(result.get("rules") or []),
        "map": {"present": _drawn(present), "simulated": _drawn(result.get("simulated"))},
    }
    if hops and (hops[0].get("node") in failed or hops[-1].get("node") in failed):
        end = hops[0] if hops[0].get("node") in failed else hops[-1]
        row.update(
            after=ENDS_AT_FAILED,
            label="Ends at what was failed",
            summary=f"{end.get('label') or 'A device'} at one end of this path is failed, so the path has no end to reach.",
        )
    return row
