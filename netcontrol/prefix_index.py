"""Longest-prefix matching over a set of IP networks.

The topology map, IPAM, the aggregate lookup, the path tracer and the Meraki
VPN check all ask which of a set of networks holds an address or a network,
the most specific first. :class:`PrefixIndex` answers that with one dict
probe per distinct prefix length instead of a scan of every network, so it
pays off when built once and asked many times; :func:`longest_prefix_match`
and :func:`longest_prefix_matches` are the one-off forms. IPv4 and IPv6 are
kept apart (an address never matches a network of the other version). Ties
(the same network listed more than once) keep their input order, so the
result does not depend on dict or set ordering.

:func:`free_prefixes` answers the other question IPAM asks of a set of
networks: the first blocks of a given length inside a parent that none of
them overlaps (the next free subnet of an aggregate or a parent prefix).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address

__all__ = ["PrefixIndex", "free_prefixes", "longest_prefix_match", "longest_prefix_matches"]


_WIDTH = {4: 32, 6: 128}


class PrefixIndex[T]:
    """``(network, item)`` pairs indexed for longest-prefix lookups."""

    def __init__(self, entries: Iterable[tuple[Network, T]]) -> None:
        # IP version -> prefix length -> network address as an int -> items.
        tables: dict[int, dict[int, dict[int, list[T]]]] = {4: {}, 6: {}}
        for network, item in entries:
            by_length = tables[network.version].setdefault(network.prefixlen, {})
            by_length.setdefault(int(network.network_address), []).append(item)
        # Per version, (length, mask, table) from the longest prefix down: a
        # lookup only masks and probes, and an address is never turned into
        # a network first (IPAM asks once per inventory host and seen address).
        self._probes: dict[int, list[tuple[int, int, dict[int, list[T]]]]] = {
            version: [
                (length, ((1 << length) - 1) << (_WIDTH[version] - length), table[length])
                for length in sorted(table, reverse=True)
            ]
            for version, table in tables.items()
        }

    def matches(self, target: Network | Address) -> list[T]:
        """The items of the most specific network that holds all of
        ``target`` (an address or a network), in input order; ``[]`` when
        none does."""
        if isinstance(target, ipaddress.IPv4Address | ipaddress.IPv6Address):
            base, prefixlen = int(target), target.max_prefixlen
        else:
            base, prefixlen = int(target.network_address), target.prefixlen
        for length, mask, table in self._probes[target.version]:
            if length > prefixlen:
                continue
            items = table.get(base & mask)
            if items:
                return list(items)
        return []

    def match(self, target: Network | Address) -> T | None:
        """The first item of :meth:`matches`, else ``None``."""
        found = self.matches(target)
        return found[0] if found else None


def longest_prefix_matches[T](target: Network | Address, entries: Iterable[tuple[Network, T]]) -> list[T]:
    """:meth:`PrefixIndex.matches` over ``entries`` for a single lookup."""
    return PrefixIndex(entries).matches(target)


def longest_prefix_match[T](target: Network | Address, entries: Iterable[tuple[Network, T]]) -> T | None:
    """:meth:`PrefixIndex.match` over ``entries`` for a single lookup."""
    return PrefixIndex(entries).match(target)


def free_prefixes(parent: Network, occupied: Iterable[Network], length: int, count: int = 1) -> list[Network]:
    """The first ``count`` networks of prefix length ``length`` inside
    ``parent`` that overlap none of ``occupied``, lowest address first, each
    aligned to its length; fewer (or none) when the parent has no more.

    Only the part of an occupied network inside the parent counts: one of
    the other IP version or outside the parent is ignored, one that holds
    the whole parent leaves nothing free. The occupied ranges are sorted,
    merged and the gaps between them walked, so the cost is O(n log n) in
    the occupied networks and never a scan of the candidate blocks (an IPv6
    /32 holds 2^32 /64s). ``ValueError`` when ``length`` is shorter than the
    parent's or longer than the address."""
    if not parent.prefixlen <= length <= parent.max_prefixlen:
        raise ValueError(f"length {length} does not fit in {parent}")
    first, last = int(parent.network_address), int(parent.broadcast_address)
    spans = sorted(
        (max(int(n.network_address), first), min(int(n.broadcast_address), last))
        for n in occupied
        if n.version == parent.version and int(n.network_address) <= last and int(n.broadcast_address) >= first
    )
    size = 1 << (parent.max_prefixlen - length)
    found: list[Network] = []
    cursor = first  # the lowest address no occupied range has covered yet
    # A sentinel span past the parent closes the last gap.
    for start, end in [*spans, (last + 1, last + 1)]:
        if len(found) >= count:
            break
        if start > cursor:
            # The gap [cursor, start - 1]: its blocks from the first aligned one.
            block = (cursor + size - 1) // size * size
            while block + size - 1 < start and len(found) < count:
                found.append(type(parent)((block, length)))
                block += size
        cursor = max(cursor, end + 1)
    return found
