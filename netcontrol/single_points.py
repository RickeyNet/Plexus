"""Single points of failure: each device, link and circuit of the map whose
loss alone cuts off a saved path, a service or devices, worst first.
``netcontrol.routes.single_points`` runs the check in the background and
stores it; what one failure affects in full is ``netcontrol.failure_impact``.

Pure logic, no database and no I/O.

- ``candidates``: what is failed, one at a time: every device, every link
  that is up now and every circuit tied to a device of the map.
- ``Survey``: the map indexed once, so that what one candidate takes away
  (``removal``) and the devices it cuts off (``reach``, by the rule of
  ``failure_impact.reach``) cost one walk of the map at most, with no tracer
  built for it.
- ``PathIndex``: which saved paths a candidate could change (``paths_for``),
  from the trace of each as the network stands. Only those are simulated;
  the others are not affected, by the proof of the design document
  ("Not affected is a claim too").
- ``Tally`` and ``report``: one candidate's result and the whole list.
- ``verdicts``: what the run decided of every candidate, redundant ones
  included, for the watch that alerts when a backup is lost
  (``netcontrol.routes.single_point_watch``).

A candidate is a **single point** when its loss cuts something off: a saved
path that works now is lost or blocked, a service goes down, or a device
loses every link to the rest of the map. It is **undecided** when nothing is
cut off for certain and something could not be decided, **not checked**
when the run ended before it was looked at in full, and **redundant**
otherwise. Undecided and not checked are counted apart, never as redundant.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from netcontrol import failure_impact
from netcontrol.integrations.pathtrace import failure
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.model import interface_key, net

__all__ = [
    "CIRCUIT",
    "DEVICE",
    "LINK",
    "NOT_CHECKED",
    "RANKED",
    "REDUNDANT",
    "ROWS_LISTED",
    "SINGLE_POINT",
    "UNDECIDED",
    "Candidate",
    "PathIndex",
    "Survey",
    "Tally",
    "candidates",
    "report",
    "verdicts",
]

DEVICE, LINK, CIRCUIT = failure.DEVICE, failure.LINK_PICK, failure.CIRCUIT
SINGLE_POINT, UNDECIDED, NOT_CHECKED, REDUNDANT = "single_point", "undecided", "not_checked", "redundant"
# How many saved paths, services and device names one row lists; its counts are whole.
ROWS_LISTED = 25
RANKED = (
    "Worst first: by the services that would go down, then the saved paths that would be cut, then the devices "
    "that would be cut off."
)
_DIRECT = ("cdp", "lldp")
_NO_LINK = ("vlan", "loopback", "tunnel", "irb", "svi")
_WORKS = ("allowed", "partial")


@dataclass(frozen=True)
class Candidate:
    """One thing failed alone: a device (``key``: its node id), a link (its
    id on the map) or a circuit (its id), as the ``failures`` the simulation
    takes."""

    kind: str
    key: Any
    label: str
    failures: tuple[failure.Failure, ...]


def _nodes(graph: Mapping[str, Any]) -> dict[Any, str]:
    return {
        node["id"]: str(node.get("label") or node["id"])
        for node in graph.get("nodes") or []
        if isinstance(node, dict) and "id" in node
    }


def _ends(edge: Mapping[str, Any]) -> tuple[tuple[Any, str], tuple[Any, str]]:
    return (
        (edge.get("from"), str(edge.get("source_interface") or "")),
        (edge.get("to"), str(edge.get("target_interface") or "")),
    )


def _live(graph: Mapping[str, Any], nodes: Mapping[Any, str]) -> list[dict]:
    """The links that join two devices of the map now: one that is down
    joins nothing, before or after."""
    return [
        edge
        for edge in graph.get("edges") or []
        if isinstance(edge, dict)
        and not Tracer._down(edge)
        and edge.get("from") in nodes
        and edge.get("to") in nodes
        and edge.get("from") != edge.get("to")
    ]


def candidates(
    graph: Mapping[str, Any], circuits: Iterable[Mapping[str, Any]] = ()
) -> tuple[list[Candidate], list[str]]:
    """``(what is failed one at a time, the circuits left out)``: every
    device of the map, every link that is up now and every circuit of
    ``circuits`` (rows with their ``terminations``) that names an interface
    of a device on the map. A circuit that names none cannot be judged: its
    name is in the second list, and it is never counted as redundant."""
    nodes = _nodes(graph)
    found = [
        Candidate(DEVICE, gid, label, (failure.Failure(failure.DEVICE, node=gid),)) for gid, label in nodes.items()
    ]
    seen: set[str] = set()
    for edge in _live(graph, nodes):
        if edge.get("id") is None or str(edge["id"]) in seen:
            continue
        seen.add(str(edge["id"]))
        (a, a_port), (b, b_port) = _ends(edge)
        label = f"{nodes[a]} {a_port}".strip() + " to " + f"{nodes[b]} {b_port}".strip()
        found.append(Candidate(LINK, edge["id"], label, (failure.Failure(failure.LINK_PICK, edge=edge["id"]),)))
    untied: list[str] = []
    for circuit in circuits:
        name = str(circuit.get("cid") or circuit.get("id"))
        try:
            picks = failure_impact.circuit_failures(circuit, set(nodes))
        except failure.PickError:
            untied.append(name)
            continue
        found.append(Candidate(CIRCUIT, int(circuit["id"]), name, tuple(picks)))
    return found, untied


# ── The map, indexed once ────────────────────────────────────────────────────


class Survey:
    """The map of ``graph`` indexed for many failures of one element each."""

    def __init__(self, graph: Mapping[str, Any]) -> None:
        self.labels = _nodes(graph)
        # Link id -> the links with it, device -> its links, (device, port) -> the links on it.
        self._by_id: dict[str, list[dict]] = {}
        self._of_node: dict[Any, list[dict]] = {node: [] for node in self.labels}
        self._on_port: dict[tuple[Any, str], list[dict]] = {}
        for edge in _live(graph, self.labels):
            self._by_id.setdefault(str(edge.get("id")), []).append(edge)
            for end, port in _ends(edge):
                self._of_node[end].append(edge)
                if port:
                    self._on_port.setdefault((end, interface_key(port)), []).append(edge)
        # Device -> the group of devices the links join it to now, and each group's size.
        self._group: dict[Any, int] = {}
        self._sizes: list[int] = []
        for node in self.labels:
            if node not in self._group:
                piece = self._walk(node, set(), set())
                self._group.update(dict.fromkeys(piece, len(self._sizes)))
                self._sizes.append(len(piece))

    def _walk(self, start: Any, failed: set[Any], gone: set[int], wanted: set[Any] | None = None) -> set[Any]:
        """The devices ``start`` reaches without the ``failed`` devices and
        the ``gone`` links (by ``id()``). With ``wanted``, the walk stops as
        soon as it has reached all of them, and takes them out of the set."""
        piece, queue = {start}, [start]
        if wanted is not None:
            wanted.discard(start)
        while queue:
            node = queue.pop()
            for edge in self._of_node[node]:
                other = edge.get("to") if edge.get("from") == node else edge.get("from")
                if other in piece or other in failed or id(edge) in gone:
                    continue
                piece.add(other)
                queue.append(other)
                if wanted is not None:
                    wanted.discard(other)
                    if not wanted:
                        return piece
        return piece

    def removal(self, candidate: Candidate) -> tuple[set[Any], list[dict], dict[Any, set[str]]]:
        """``(the devices that are down, the links that go down, device ->
        the ``interface_key`` of each of its interfaces that goes down)``
        with ``candidate`` failed. A failed link takes the port at each end;
        the far port of any other link that goes down is taken only where
        the two ends are neighbors by CDP or LLDP, since across something
        Plexus does not see it may stay up. An interface that is no
        physical port (a VLAN interface, a subinterface, a tunnel, a
        loopback) takes no link with it."""
        failed = {pick.node for pick in candidate.failures if pick.kind == failure.DEVICE}
        cut: dict[int, dict] = {}
        ports: dict[Any, set[str]] = {}
        for pick in candidate.failures:
            if pick.kind == failure.DEVICE:
                gone = self._of_node.get(pick.node, [])
            elif pick.kind == failure.LINK_PICK:
                gone = self._by_id.get(str(pick.edge), [])
            else:
                key = interface_key(pick.interface)
                ports.setdefault(pick.node, set()).add(key)
                physical = not key.startswith(_NO_LINK) and "." not in pick.interface
                gone = self._on_port.get((pick.node, key), []) if physical else []
            for edge in gone:
                cut[id(edge)] = edge
                if pick.kind != failure.LINK_PICK and str(edge.get("protocol") or "").lower() not in _DIRECT:
                    continue
                for end, port in _ends(edge):
                    if port:
                        ports.setdefault(end, set()).add(interface_key(port))
        for node in failed:
            ports.pop(node, None)
        return failed, list(cut.values()), ports

    def reach(self, removed: tuple[set[Any], list[dict], dict[Any, set[str]]]) -> failure_impact.Reach:
        """The ``Reach`` of a ``removal``: the devices that are down and
        those no link joins to the rest of the map any longer, by the rule
        of ``failure_impact.reach``."""
        failed, cut, ports = removed
        found = failure_impact.Reach(failed=set(failed), ports=ports)
        gone = {id(edge) for edge in cut}
        # Only a device next to what went down can be the start of a part that fell off.
        starts: dict[int, list[Any]] = {}
        for edge in cut:
            for end, _port in _ends(edge):
                if end not in failed and end not in starts.setdefault(self._group[end], []):
                    starts[self._group[end]].append(end)
        for group, beside in starts.items():
            wanted = set(beside)
            self._walk(beside[0], failed, gone, wanted)
            if not wanted:
                continue  # every neighbor still reaches the others: nothing fell off
            pieces: list[set[Any]] = []
            placed: set[Any] = set()
            for start in beside:
                if start not in placed:
                    pieces.append(self._walk(start, failed, gone))
                    placed |= pieces[-1]
            standing = self._sizes[group] - sum(1 for node in failed if self._group.get(node) == group)
            found.cut_off.update(failure_impact.cut_off_pieces(pieces, standing))
        return found


# ── Which saved paths a candidate could change ───────────────────────────────


def _mask(network: Any) -> tuple[int, int]:
    return int(network.network_address), int(network.netmask)


class PathIndex:
    """The saved paths by what they rest on now. A failure can change a path
    only when it takes away something the path rests on:

    - a device or a link one of its followed paths passes (requests and
      replies, every equal-cost path), or a link or a port of such a device:
      a gateway group or a firewall pair moves when a member loses a link
    - a device that holds an address one of those devices holds too (the
      other member of a gateway group or a pair), or a link of it
    - any device at all, when a device on the path holds a BGP route that
      covers an end of the flow: such a route can come from a device the
      traffic never passes

    ``owners``: address -> the devices that hold it (``Tracer.ip_owner``)."""

    def __init__(self, sources: Mapping[str, Any], owners: Mapping[str, list[Any]]) -> None:
        self._blocks = sources.get("host_forwarding") or {}
        self._sharing: dict[Any, set[Any]] = {}
        for holders in owners.values():
            if len(holders) > 1:
                for node in holders:
                    self._sharing.setdefault(node, set()).update(holders)
        self._by_node: dict[Any, set[int]] = {}
        self._by_edge: dict[str, set[int]] = {}
        self._learned: set[int] = set()
        self._bgp: dict[Any, list[tuple[int, int]]] = {}
        self.has_broken_path = False

    def _bgp_routes(self, node: Any) -> list[tuple[int, int]]:
        if node not in self._bgp:
            found = []
            for route in (self._blocks.get(node) or {}).get("routes") or []:
                if route.get("kind") != "dynamic" or not str(route.get("source") or "").lower().startswith("bgp"):
                    continue
                prefix = net(route.get("prefix"))
                if prefix is not None and prefix.version == 4:
                    found.append(_mask(prefix))
            self._bgp[node] = found
        return self._bgp[node]

    def add(self, path_id: int, path: Mapping[str, Any], present: Mapping[str, Any]) -> None:
        """Index a saved path by ``present``, its trace as the network stands."""
        if present.get("verdict") not in _WORKS:
            # A stopped trace can omit every dependency beyond the break.
            self.has_broken_path = True
        nodes: set[Any] = set()
        for side in ("request", "reply"):
            direction = present.get(side) or {}
            for way in (direction, *(direction.get("paths") or [])):
                for hop in way.get("hops") or []:
                    if hop.get("node") is not None:
                        nodes.add(hop["node"])
                    if hop.get("edge") is not None:
                        self._by_edge.setdefault(str(hop["edge"]), set()).add(path_id)
        ends = [_mask(end) for end in (net(path.get("source")), net(path.get("destination"))) if end is not None]
        for node in nodes:
            for each in (node, *self._sharing.get(node, ())):
                self._by_node.setdefault(each, set()).add(path_id)
            if path_id not in self._learned and any(
                (address & mask & end_mask) == (end & mask & end_mask)
                for address, mask in self._bgp_routes(node)
                for end, end_mask in ends
            ):
                self._learned.add(path_id)

    def paths_for(self, candidate: Candidate, removed: tuple[set[Any], list[dict], dict[Any, set[str]]]) -> set[int]:
        """The ids of the saved paths ``candidate`` could change."""
        failed, cut, _ports = removed
        found: set[int] = set()
        for node in failed:
            found |= self._by_node.get(node, set())
        for edge in cut:
            found |= self._by_edge.get(str(edge.get("id")), set())
            for end, _port in _ends(edge):
                found |= self._by_node.get(end, set())
        for pick in candidate.failures:
            if pick.kind == failure.INTERFACE:
                found |= self._by_node.get(pick.node, set())
        if failed:
            found |= self._learned
        return found


# ── One candidate's result, and the list ─────────────────────────────────────


@dataclass
class Tally:
    """What failing one candidate alone does, as far as it was checked.
    ``reached``: its devices and services were worked out. ``pending``: how
    many saved paths it could change were not simulated before the run
    ended."""

    candidate: Candidate
    reached: bool = False
    cut_off: list[str] = field(default_factory=list)
    services: list[dict] = field(default_factory=list)
    paths: list[dict] = field(default_factory=list)
    pending: int = 0

    def weigh(self, found: failure_impact.Reach, labels: Mapping[Any, str], services: list[dict]) -> None:
        """Take the devices ``found`` cuts off and the ``services`` rows
        (``failure_impact.service_rows``) of this candidate."""
        self.reached = True
        self.cut_off = sorted((labels.get(node, str(node)) for node in found.cut_off), key=str.lower)
        self.services = services

    def _counts(self) -> tuple[int, int, int, int, int]:
        """``(services down, saved paths cut, devices cut off, saved paths
        unknown, services unknown)``. Without a working baseline we can
        show neither a new loss nor a backup."""
        down = vague = cut = unsure = 0
        for row in self.services:
            if row["before"] not in failure_impact.WORKING_SERVICE or row["after"] == failure_impact.UNKNOWN:
                vague += 1
            elif row["after"] == failure_impact.DOWN:
                down += 1
        for row in self.paths:
            if row["before"] not in _WORKS or row["after"] == failure.UNDECIDED:
                unsure += 1
            elif row["after"] in (failure.LOST, failure.BLOCKED_NEW):
                cut += 1
        return down, cut, len(self.cut_off), unsure, vague

    @property
    def status(self) -> str:
        down, cut, devices, unsure, vague = self._counts()
        if down or cut or devices:
            return SINGLE_POINT
        if unsure or vague:
            return UNDECIDED
        return REDUNDANT if self.reached and not self.pending else NOT_CHECKED

    def rank(self) -> tuple:
        down, cut, devices, unsure, vague = self._counts()
        return (-down, -cut, -devices, -(unsure + vague), self.candidate.label.lower(), str(self.candidate.key))

    def summary(self) -> str:
        """What its loss alone does, in a sentence or two."""
        down, cut, devices, unsure, vague = self._counts()

        def count(pairs: tuple[tuple[int, str], ...]) -> str:
            return ", ".join(f"{n} {word}{'' if n == 1 else 's'}" for n, word in pairs if n)

        said = []
        if lost := count(((down, "service"), (cut, "saved path"), (devices, "device"))):
            said.append(f"Its loss alone would take down or cut off: {lost}.")
        if open_ := count(((unsure, "saved path"), (vague, "service"))):
            said.append(f"Not decided: {open_}.")
        if self.pending or not self.reached:
            said.append("The run ended before it was checked in full.")
        return " ".join(said) or "Its loss alone cuts nothing off."

    def row(self) -> dict[str, Any]:
        """The candidate as the list shows it. ``pick`` is the parameter of
        ``/api/topology/failure/impact`` that fails it, for the full detail."""
        down, cut, devices, unsure, vague = self._counts()
        candidate = self.candidate
        shown = [row for row in self.paths if row["after"] != failure_impact.ENDS_AT_FAILED]
        return {
            "kind": candidate.kind,
            "id": candidate.key,
            "label": candidate.label,
            "pick": {candidate.kind: candidate.key},
            "status": self.status,
            "summary": self.summary(),
            "checked_in_full": self.reached and not self.pending,
            "saved_paths": {
                "cut": cut,
                "unknown": unsure,
                "not_checked": self.pending,
                "rows": [
                    {key: row[key] for key in ("id", "name", "before", "after", "label", "summary")}
                    for row in shown[:ROWS_LISTED]
                ],
            },
            "services": {
                "down": down,
                "unknown": vague,
                "sla_at_risk": sum(1 for row in self.services if row["sla_at_risk"]),
                "rows": [
                    {key: row[key] for key in ("id", "name", "before", "after", "summary", "sla_at_risk")}
                    for row in self.services[:ROWS_LISTED]
                ],
            },
            "devices": {"cut_off": devices, "labels": self.cut_off[:ROWS_LISTED]},
        }


def report(tallies: Iterable[Tally]) -> dict[str, Any]:
    """The list: ``single_points`` worst first (``RANKED``), ``undecided``
    and ``not_checked`` apart, and ``counts`` of each with ``redundant``,
    which only holds candidates checked in full with nothing cut off and
    nothing undecided."""
    rows: dict[str, list[Tally]] = {SINGLE_POINT: [], UNDECIDED: [], NOT_CHECKED: [], REDUNDANT: []}
    kinds: dict[str, dict[str, int]] = {}
    total = 0
    for tally in tallies:
        total += 1
        rows[tally.status].append(tally)
        of_kind = kinds.setdefault(tally.candidate.kind, dict.fromkeys(rows, 0))
        of_kind[tally.status] += 1
    for found in rows.values():
        found.sort(key=Tally.rank)
    return {
        "counts": {"candidates": total, **{status: len(found) for status, found in rows.items()}},
        "by_kind": kinds,
        "single_points": [tally.row() for tally in rows[SINGLE_POINT]],
        "undecided": [tally.row() for tally in rows[UNDECIDED]],
        "not_checked": [
            {"kind": t.candidate.kind, "id": t.candidate.key, "label": t.candidate.label} for t in rows[NOT_CHECKED]
        ],
    }


def verdicts(tallies: Iterable[Tally], *, paths_complete: bool = True) -> list[dict[str, Any]]:
    """What the run decided of every candidate: its ``kind``, ``ref`` (its
    key as text), ``label``, ``status`` (``SINGLE_POINT``, ``UNDECIDED``,
    ``NOT_CHECKED`` or ``REDUNDANT``), ``summary`` and, for a device that is
    an inventory host, its ``host_id``. A broken or untraced saved path
    can leave dependencies out of the index altogether. Until it works,
    the watch cannot infer a backup even from a tally with no path rows."""
    found = []
    for tally in tallies:
        candidate = tally.candidate
        host = candidate.key if candidate.kind == DEVICE and type(candidate.key) is int else None
        status = tally.status
        if status == REDUNDANT and not paths_complete:
            status = UNDECIDED
        found.append(
            {
                "kind": candidate.kind,
                "ref": str(candidate.key),
                "label": candidate.label,
                "status": status,
                "summary": tally.summary(),
                "host_id": host,
            }
        )
    return found
