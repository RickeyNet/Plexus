"""Host down or unreachable: which down hosts are the root cause.

Pure classification, no database and no I/O; ``netcontrol.routes.monitoring``
feeds it the down hosts and the stored neighbor links after each poll sweep
and raises the alerts.

The graph: inventory hosts joined by their layer 2 neighbor links
(``topology_links`` rows whose neighbor resolved to an inventory host, in
both directions; ``LINK_PROTOCOLS``). Routing adjacencies (OSPF, BGP rows)
are left out: a routing peer is often several hops away, so its being down
says nothing about the path to it.

A host's manual "depends on" parents (``routes.db.host_dependencies``: set
on the host, or on its inventory group for every host of the group) are one
more way in to it, one way only.

- a down host with at least one neighbor or parent that is not down is a
  **root cause** (it is down while the path to it works);
- a down host all of whose neighbors and parents are down is **unreachable
  behind** the root causes found by walking back through those down hosts;
- a set of down hosts with no way in that is up at all (an isolated site)
  gets one root cause: a host with no manual parent in the set, then the
  host with the most neighbors, the lowest id on a tie. A host with no
  links and no parent is therefore always its own root cause.

A neighbor that is not down (up, never polled, awaiting confirmation) counts
as up. ``classify_groups`` is the general form, also used for the entities
that integrations collect (``netcontrol.integrations.entity_dependencies``).
"""

from __future__ import annotations

from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# The ``topology_links.protocol`` values that are layer 2 neighbors: CDP,
# LLDP, and the direct links inferred from MAC address tables. ``ospf`` and
# ``bgp`` rows (routing adjacencies) are not.
LINK_PROTOCOLS: tuple[str, ...] = ("cdp", "lldp", "inferred-fdb")

# The alert metrics: the root cause, and a host unreachable behind it.
METRIC_DOWN = "host_down"
METRIC_UNREACHABLE = "host_unreachable"
METRICS: tuple[str, ...] = (METRIC_DOWN, METRIC_UNREACHABLE)
ALERT_TYPE = "status"


@dataclass(frozen=True)
class Reachability:
    """The class of one down host.

    ``root_cause``: the host is down itself. ``behind``: for a host that is
    not, the root causes of its set (ascending ids). ``unreachable``: for a
    root cause, the hosts of its set that are unreachable behind it
    (ascending ids)."""

    host_id: Any
    root_cause: bool
    behind: tuple[Any, ...] = ()
    unreachable: tuple[Any, ...] = ()


def neighbor_map(pairs: Iterable[tuple[int, int]]) -> dict[int, set[int]]:
    """Each host's neighbors from link ``(a, b)`` pairs, both directions;
    a link from a host to itself is dropped."""
    neighbors: dict[int, set[int]] = {}
    for a, b in pairs:
        a, b = int(a), int(b)
        if a == b:
            continue
        neighbors.setdefault(a, set()).add(b)
        neighbors.setdefault(b, set()).add(a)
    return neighbors


def dependency_cycle(parents: Mapping[int, Collection[int]]) -> list[int]:
    """A cycle of manual "depends on" parents (``[a, b, a]``: a depends on
    b, which depends on a), or ``[]`` when there is none. The API refuses an
    edit that would make one: no host could be a root cause in it."""
    state: dict[int, int] = {}  # 1: on the current path, 2: done
    for start in sorted(parents):
        if state.get(start):
            continue
        path: list[int] = []
        stack: list[tuple[int, list[int]]] = [(start, sorted(parents.get(start, ())))]
        state[start] = 1
        path.append(start)
        while stack:
            node, todo = stack[-1]
            if not todo:
                stack.pop()
                path.pop()
                state[node] = 2
                continue
            nxt = todo.pop(0)
            if state.get(nxt) == 1:
                return [*path[path.index(nxt) :], nxt]
            if not state.get(nxt):
                state[nxt] = 1
                path.append(nxt)
                stack.append((nxt, sorted(parents.get(nxt, ()))))
    return []


def classify(
    down: Iterable[int],
    neighbors: Mapping[int, set[int]],
    parents: Mapping[int, Collection[int]] | None = None,
) -> dict[int, Reachability]:
    """The class of every host of ``down`` (``neighbor_map``: the links).

    ``parents``: each host's manual "depends on" hosts
    (``routes.db.host_dependencies``). A parent is one more way in to the
    host, like a link, but one way only: the parent does not get the host
    as a way in. A host whose links and parents are all down is behind."""
    parents = parents or {}
    ways_in: dict[int, list[frozenset[int]]] = {}
    for host in {*neighbors, *parents}:
        found = frozenset(int(n) for n in (*neighbors.get(host, ()), *parents.get(host, ())) if int(n) != host)
        if found:
            ways_in[int(host)] = [found]
    upstream = {int(h): frozenset(int(p) for p in found) for h, found in parents.items()}
    return classify_groups(down, ways_in, upstream=upstream)


def classify_groups(
    down: Iterable[Hashable],
    ways_in: Mapping[Any, Sequence[Collection[Any]]],
    *,
    upstream: Mapping[Any, Collection[Any]] | None = None,
) -> dict[Any, Reachability]:
    """The class of every node of ``down`` in a dependency graph: the
    classifier behind ``classify`` (inventory hosts) and
    ``netcontrol.integrations.entity_dependencies`` (API-collected
    entities). Node ids are any sortable values of one type.

    ``ways_in[node]``: groups of the nodes it is reached through. A down
    node is **cut off** when one of its groups has every member down (a
    group is redundant paths: all of them must fail; a node that is lost
    when any one of several parents fails gets one group per parent). A
    down node that is not cut off (no group, or every group has a member
    that is not down) is a **root cause**.

    A cut-off node is **behind** the root causes found by walking back from
    it through the members of its fully down groups (and on through those
    of every cut-off node met; a root cause ends the walk). Cut-off nodes
    whose walk meets no root cause (a ring of down nodes with no way in
    that is up: a whole site down) get one root cause per connected set:
    the node with no ``upstream`` node (a manual parent) in the set first,
    then the one with the most nodes it is reached through, then the lowest
    id; the walk is then made again."""
    down_ids: set[Any] = set(down)
    upstream = upstream or {}
    groups = {n: [frozenset(g) for g in ways_in.get(n, ()) if g] for n in down_ids}
    cut = {n: [g for g in groups[n] if g <= down_ids] for n in down_ids}
    roots = {n for n in down_ids if not cut[n]}

    def walk(start: Any) -> set[Any]:
        found: set[Any] = set()
        seen = {start}
        stack = [start]
        while stack:
            for group in cut[stack.pop()]:
                for other in group:
                    if other in seen:
                        continue
                    seen.add(other)
                    if other in roots:
                        found.add(other)
                    else:
                        stack.append(other)
        return found

    behind: dict[Any, set[Any]] = {}
    pending = sorted(n for n in down_ids if n not in roots)
    while pending:
        for node in pending:
            behind[node] = walk(node)
        lost = [n for n in pending if not behind[n]]
        if not lost:
            break
        # One root cause per connected set of the nodes that reached none.
        lost_set = set(lost)
        links: dict[Any, set[Any]] = {n: set() for n in lost}
        for node in lost:
            for group in cut[node]:
                for other in group & lost_set:
                    links[node].add(other)
                    links[other].add(node)
        seen: set[Any] = set()
        for start in lost:
            if start in seen:
                continue
            members = {start}
            stack = [start]
            while stack:
                for other in links[stack.pop()]:
                    if other not in members:
                        members.add(other)
                        stack.append(other)
            seen |= members

            def rank(n: Any, members: set[Any] = members) -> tuple[bool, int, Any]:
                degree = len(set().union(*groups[n])) if groups[n] else 0
                return (bool(set(upstream.get(n, ())) & members), -degree, n)

            roots.add(min(members, key=rank))
        pending = [n for n in pending if n not in roots]

    result: dict[Any, Reachability] = {}
    under: dict[Any, list[Any]] = {r: [] for r in roots}
    for node, found in behind.items():
        if node in roots:
            continue
        for root in found:
            under[root].append(node)
        result[node] = Reachability(node, False, behind=tuple(sorted(found)))
    for root in roots:
        result[root] = Reachability(root, True, unreachable=tuple(sorted(under[root])))
    return result
