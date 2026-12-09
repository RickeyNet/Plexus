"""The Sync Scope of an external IPAM source: which part of the provider a
sync pulls, and which addresses a scoped source covers. No I/O.

The scope is ``key=value`` pairs separated by commas; an empty scope pulls
everything. The keys each provider accepts (a value with no key is the
first one):

- netbox: ``site`` (slug), ``tenant`` (slug), ``vrf`` (name), ``within``
- phpipam: ``section`` (name or id), ``within``
- infoblox: ``network_view`` (name), ``within``

``within=<cidr>`` may repeat; every other key is given at most once.
:func:`parse_sync_scope` is the one parser: the source routes validate with
it (a ``ValueError`` names the bad key or CIDR) and the adapters in
``netcontrol.routes.ipam_adapters`` read it to filter on the provider's API.
:func:`filter_snapshot` then applies ``within`` to the normalised prefixes
and keeps only the allocations inside a kept prefix, for every provider.

:func:`scope_ranges` says which addresses a scoped source covers, for
reconciliation and push: its ``within`` ranges when that is all the scope
says, else its synced prefixes (a site, tenant, VRF, section or network view
cannot be read from an address). Address math goes through
``netcontrol.prefix_index``.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from netcontrol.prefix_index import Network, PrefixIndex

__all__ = [
    "SCOPE_MAX",
    "SyncScope",
    "filter_snapshot",
    "holds",
    "parse_sync_scope",
    "range_index",
    "scope_hint",
    "scope_keys",
    "scope_ranges",
]

# The ``ipam_sources.sync_scope`` column is edited as at most this much text.
SCOPE_MAX = 255

_KEYS: dict[str, tuple[str, ...]] = {
    "netbox": ("site", "tenant", "vrf", "within"),
    "phpipam": ("section", "within"),
    "infoblox": ("network_view", "within"),
}
# The key of a value given with no key: what the field meant before it had keys.
_BARE_KEY = {"netbox": "site", "phpipam": "section", "infoblox": "network_view"}
_PLACEHOLDERS = {
    "site": "<slug>",
    "tenant": "<slug>",
    "vrf": "<name>",
    "section": "<name or id>",
    "network_view": "<name>",
    "within": "<cidr>",
}
# NetBox filters sites and tenants by slug.
_SLUG_KEYS = frozenset({"site", "tenant"})
_SLUG = re.compile(r"^[-A-Za-z0-9_]+$")
_SHOWN_MAX = 60


@dataclass(frozen=True)
class SyncScope:
    """A parsed Sync Scope: ``filters`` (every key but ``within``, by key)
    and the ``within`` networks."""

    filters: dict[str, str] = field(default_factory=dict)
    within: tuple[Network, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.filters and not self.within


def scope_keys(provider: str | None) -> tuple[str, ...]:
    """The keys ``provider`` accepts; ``()`` for one that takes no scope."""
    return _KEYS.get(str(provider or ""), ())


def scope_hint(provider: str | None) -> str:
    """One line of the accepted syntax, for the source dialog."""
    keys = scope_keys(provider)
    if not keys:
        return ""
    pairs = ", ".join(f"{key}={_PLACEHOLDERS[key]}" for key in keys)
    bare = _BARE_KEY[str(provider)].replace("_", " ")
    return f"Comma-separated: {pairs} (within may repeat). A value with no key is a {bare}. Empty pulls everything."


def _shown(value: str) -> str:
    return value if len(value) <= _SHOWN_MAX else value[: _SHOWN_MAX - 3] + "..."


def parse_sync_scope(provider: str | None, text: str | None) -> SyncScope:
    """The scope ``text`` of a source of ``provider``. ``ValueError`` with a
    message naming the bad key, value or CIDR when it is not valid."""
    raw = str(text or "").strip()
    if not raw:
        return SyncScope()
    if len(raw) > SCOPE_MAX:
        raise ValueError(f"Sync Scope is longer than {SCOPE_MAX} characters")
    keys = scope_keys(provider)
    if not keys:
        raise ValueError("Sync Scope: this provider takes no scope")
    filters: dict[str, str] = {}
    within: list[Network] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            key, _, value = part.partition("=")
            key, value = key.strip().lower(), value.strip()
        else:
            key, value = _BARE_KEY[str(provider)], part
        if key not in keys:
            raise ValueError(f"Sync Scope: unknown key '{_shown(key)}'; this provider accepts {', '.join(keys)}")
        if not value:
            raise ValueError(f"Sync Scope: '{key}' needs a value")
        if key == "within":
            try:
                network = ipaddress.ip_network(value, strict=False)
            except ValueError:
                raise ValueError(f"Sync Scope: '{_shown(value)}' is not a valid CIDR for 'within'") from None
            if network not in within:
                within.append(network)
            continue
        if key in filters:
            raise ValueError(f"Sync Scope: '{key}' is given more than once")
        if key in _SLUG_KEYS and not _SLUG.match(value):
            raise ValueError(f"Sync Scope: '{key}' takes a slug (letters, digits, - and _), not '{_shown(value)}'")
        filters[key] = value
    return SyncScope(filters=filters, within=tuple(within))


def _network(value: object) -> Network | None:
    """An address (as a host network) or a network; ``None`` when ``value``
    is neither."""
    try:
        return ipaddress.ip_network(str(value or "").strip(), strict=False)
    except ValueError:
        return None


def range_index(networks: Iterable[Network | str]) -> PrefixIndex[Network]:
    """The networks (or subnet texts; invalid ones are skipped) to ask
    :func:`holds`."""
    entries: list[tuple[Network, Network]] = []
    for item in networks:
        network = item if isinstance(item, ipaddress.IPv4Network | ipaddress.IPv6Network) else _network(item)
        if network is not None:
            entries.append((network, network))
    return PrefixIndex(entries)


def holds(ranges: PrefixIndex[Network] | None, value: object) -> bool:
    """Whether one of ``ranges`` holds all of ``value`` (an address or a
    network). ``None`` ranges (an unscoped source) hold every address; a
    value that is no address is held by none."""
    if ranges is None:
        return True
    target = _network(value)
    return target is not None and ranges.match(target) is not None


def filter_snapshot(scope: SyncScope, prefixes: list[dict], allocations: list[dict]) -> tuple[list[dict], list[dict]]:
    """The prefixes inside a ``within`` range (all of them when the scope has
    none) and the allocations inside a kept prefix. An empty scope keeps
    everything, allocations outside every prefix included."""
    if scope.is_empty:
        return prefixes, allocations
    if scope.within:
        within = range_index(scope.within)
        prefixes = [prefix for prefix in prefixes if holds(within, prefix.get("subnet"))]
    kept = range_index(str(prefix.get("subnet") or "") for prefix in prefixes)
    allocations = [allocation for allocation in allocations if holds(kept, allocation.get("address"))]
    return prefixes, allocations


def scope_ranges(scope: SyncScope, synced_subnets: Iterable[str]) -> PrefixIndex[Network] | None:
    """The addresses a source with ``scope`` covers: ``None`` (all) for an
    empty scope, its ``within`` ranges when that is all it says, else its
    ``synced_subnets``."""
    if scope.is_empty:
        return None
    if not scope.filters:
        return range_index(scope.within)
    return range_index(synced_subnets)
