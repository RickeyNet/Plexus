"""Host down or unreachable: which down hosts are the root cause.

Pure classification, no database and no I/O; ``netcontrol.routes.monitoring``
feeds it the down hosts and the stored neighbor links after each poll sweep
and raises the alerts.

The graph: inventory hosts joined by their layer 2 neighbor links
(``topology_links`` rows whose neighbor resolved to an inventory host, in
both directions; ``LINK_PROTOCOLS``). Routing adjacencies (OSPF, BGP rows)
are left out: a routing peer is often several hops away, so its being down
says nothing about the path to it.

For each connected set of down hosts:

- a down host with at least one neighbor that is not down is a **root
  cause** (it is down while the path to it works);
- a down host all of whose neighbors are down is **unreachable behind** the
  root causes of its set;
- a set with no neighbor that is up at all (an isolated site, a host with no
  links) gets one root cause: the host with the most neighbors, the lowest
  id on a tie. A host with no links is therefore always its own root cause.

A neighbor that is not down (up, never polled, awaiting confirmation) counts
as up.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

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

    host_id: int
    root_cause: bool
    behind: tuple[int, ...] = ()
    unreachable: tuple[int, ...] = ()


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


def _down_sets(down: set[int], neighbors: Mapping[int, set[int]]) -> list[list[int]]:
    """The connected sets of down hosts (through down neighbors only), each
    sorted, in order of their lowest id."""
    seen: set[int] = set()
    sets: list[list[int]] = []
    for start in sorted(down):
        if start in seen:
            continue
        seen.add(start)
        members = [start]
        stack = [start]
        while stack:
            for other in neighbors.get(stack.pop(), ()):
                if other in down and other not in seen:
                    seen.add(other)
                    members.append(other)
                    stack.append(other)
        sets.append(sorted(members))
    return sets


def classify(down: Iterable[int], neighbors: Mapping[int, set[int]]) -> dict[int, Reachability]:
    """The class of every host of ``down`` (``neighbor_map``: the links)."""
    down_ids = {int(h) for h in down}
    result: dict[int, Reachability] = {}
    for members in _down_sets(down_ids, neighbors):
        roots = [h for h in members if any(n not in down_ids for n in neighbors.get(h, ()))]
        if not roots:
            # No way in at all: the best connected host stands for the set.
            roots = [min(members, key=lambda h: (-len(neighbors.get(h, ())), h))]
        root_ids = tuple(roots)
        behind_ids = tuple(h for h in members if h not in root_ids)
        for h in root_ids:
            result[h] = Reachability(h, True, unreachable=behind_ids)
        for h in behind_ids:
            result[h] = Reachability(h, False, behind=root_ids)
    return result
