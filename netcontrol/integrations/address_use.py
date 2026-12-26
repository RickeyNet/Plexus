"""Addresses in use a topology collection feeds IPAM: the vendor-neutral part.

IPAM counts an address as in use (seen) when an inventory device's ARP
table or a DHCP server's lease holds it (``routes/db/ipam.py``, "Addresses
seen live on the network"). The users a remote access source connects reach
no ARP table, so a collection turns the addresses it found in use into
``dhcp_leases`` records, and the ranges they fill into ``dhcp_scopes``
records, of the shape ``replace_dhcp_server_snapshot`` takes;
``netcontrol.routes.lease_feed`` stores them as the leases and scopes of the
source's collection-fed IPAM DHCP server (the lease feed). IPAM then counts
the leases as seen with no change of its own, and the DHCP pool monitoring
(``netcontrol.dhcp_pools.record_server_scopes``) tracks and alerts on the
scopes' fill. Pure: no database, no network.

Each vendor's builder, ``address_use(raw, snapshot)`` in
``netcontrol.integrations.<vendor>.address_use`` (Cato, Appgate, FMC,
Panorama, Meraki), answers ``None`` when the collection did not read who
is connected (nothing is to change: the stored leases stay), else:

  - ``leases``: ``dhcp_leases`` records (``lease_record``), one per address, the
    first wins;
  - ``scopes``: ``dhcp_scopes`` records (``pool_scopes``; Cato's site
    ranges: ``dhcp_pools.range_scope``);
  - ``counts``: what was found;
  - ``panels``: where the "IPAM addresses in use" section goes and its
    count rows, ``{"node_id" or "site_id": ..., "rows": [(label, value)]}``.

Shared here:

  - ``vpn_pools``: every "VPN address pools" table of a snapshot, the ones
    the subnet index lists as IPAM's VPN pools (``meraki.subnets``: each
    site's and each cloud node's), read by column name;
  - ``remote_user_leases``: each connected user's tunnel address as an
    ``active`` lease: ``hostname`` the device, else the user;
    ``client_id`` the user; ``metadata`` ``source`` ``remote_user``,
    ``user_id`` and ``pool``. ``scope_subnet`` is the most specific pool
    that holds the address (``holder``), else ``""`` (an address handed out
    by AAA or a relay outside every listed pool is still in use) unless only
    pooled addresses are wanted (Cato);
  - ``pool_scopes``: each IPv4 pool of up to ``MAX_POOL_SIZE`` addresses:
    the table's "Range" (``first-last``) inside the pool's network when it
    gives one, else the network less its network and broadcast addresses
    (``usable_span``, as IPAM counts a subnet); used = the leases inside it
    that hold their address;
  - ``remote_access_use``: both for a source whose connected users and
    pools are all it feeds (Appgate, FMC, Panorama, Meraki), and
    ``remote_user_rows``, the rows of its section;
  - ``kept_scopes``: for a builder that answers ``scopes`` ``None`` (it read
    who is connected but not the pools: OPNsense without config.xml), the
    scopes stored before with their use counted again from the new leases,
    and those leases placed in them.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Iterable, Sequence
from typing import Any

from netcontrol.integrations.dhcp_pools import MAX_POOL_SIZE, holding_addresses, range_scope, usable_span
from netcontrol.integrations.meraki.clients import normalize_mac
from netcontrol.integrations.meraki.subnets import _cidr, _named, _table

# The ``metadata.source`` of a connected user's lease (IPAM names the holder
# "<vendor> remote user <client_id>").
REMOTE_USER = "remote_user"
POOL_TABLE = "VPN address pools"

_Network = ipaddress.IPv4Network | ipaddress.IPv6Network
_Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def _text(value: Any) -> str:
    return str(value or "").strip()


def address_of(value: Any) -> _Address | None:
    """The address ``value`` names, or ``None``."""
    try:
        return ipaddress.ip_address(_text(value))
    except ValueError:
        return None


def lease_record(
    address: str,
    state: str,
    scope: str,
    *,
    mac: Any = None,
    hostname: Any = None,
    client_id: Any = None,
    starts_at: str = "",
    ends_at: str = "",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One ``dhcp_leases`` record of ``replace_dhcp_server_snapshot``."""
    return {
        "address": address,
        "scope_subnet": scope,
        "mac_address": normalize_mac(mac) if mac else "",
        "hostname": _text(hostname),
        "client_id": _text(client_id),
        "state": state,
        "starts_at": starts_at or "",
        "ends_at": ends_at or "",
        "metadata": metadata or {},
    }


def by_specificity(entries: Iterable[tuple[str, str]]) -> list[tuple[_Network, str]]:
    """``(network, name)`` of each ``(cidr, name)``, the most specific first,
    as ``holder`` takes them."""
    networks = [(ipaddress.ip_network(cidr), name) for cidr, name in entries]
    return sorted(networks, key=lambda item: item[0].prefixlen, reverse=True)


def holder(address: Any, networks: Sequence[tuple[_Network, str]]) -> tuple[str, str]:
    """``(network, name)`` of the most specific of ``networks`` (sorted most
    specific first, ``by_specificity``) that holds ``address``; ``("", "")``
    when none does."""
    for network, name in networks:
        if address.version == network.version and address in network:
            return str(network), name
    return "", ""


def vpn_pools(snapshot: dict, *, node_id: str | None = None) -> list[dict[str, str]]:
    """Every VPN pool of the snapshot, each network once (the first table
    listing it wins): ``cidr``, ``name`` (the "Name" or "Pool" column),
    ``range`` (the "Range" column, ``""`` without one), ``site_id`` and
    ``site`` (the name of the site whose table lists it; ``""`` for a cloud
    node's). Read from each site's and each cloud node's "VPN address pools"
    table, as the subnet index lists IPAM's VPN pools; ``node_id``: from that
    node's table only."""
    found: dict[str, dict[str, str]] = {}

    def read(sections: Any, site_id: str, site: str) -> None:
        columns, rows = _table(sections if isinstance(sections, list) else [], POOL_TABLE)
        if "Subnet" not in columns:
            return
        for row in rows:
            cidr = _cidr(_named(row, columns, "Subnet"))
            if not cidr or cidr in found or cidr in ("0.0.0.0/0", "::/0"):
                continue
            found[cidr] = {
                "cidr": cidr,
                "name": _named(row, columns, "Name") or _named(row, columns, "Pool"),
                "range": _named(row, columns, "Range"),
                "site_id": site_id,
                "site": site,
            }

    if node_id is None:
        for site in snapshot.get("sites") or []:
            if isinstance(site, dict):
                read(site.get("sections"), _text(site.get("id")), _text(site.get("name")))
    for node in snapshot.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        wanted = node.get("id") == node_id if node_id is not None else node.get("kind") == "cloud"
        if wanted:
            read(node.get("sections"), _text(node.get("site")), "")
    return list(found.values())


def remote_user_leases(
    users: Iterable[dict[str, Any]],
    networks: Sequence[tuple[_Network, str]],
    into: dict[str, dict[str, Any]],
    *,
    in_pool_only: bool = False,
) -> tuple[int, int]:
    """Add to ``into`` (address -> lease) an ``active`` lease for each
    connected user's tunnel address that holds none yet. A user is a dict:
    ``address``, ``name``, ``email``, ``user_id``, ``device``, and optionally
    ``mac`` and ``metadata`` (more lease metadata). ``networks``: the pools,
    ``by_specificity``. ``in_pool_only``: an address in no pool is left out.
    Returns how many were stored in a pool and outside every pool."""
    in_pools = outside = 0
    for user in users:
        address = address_of(user.get("address"))
        if address is None or str(address) in into:
            continue
        pool, pool_name = holder(address, networks)
        if in_pool_only and not pool:
            continue
        name = _text(user.get("name")) or _text(user.get("email")) or _text(user.get("user_id"))
        into[str(address)] = lease_record(
            str(address),
            "active",
            pool,
            mac=user.get("mac"),
            hostname=_text(user.get("device")) or name,
            client_id=name,
            metadata={
                "source": REMOTE_USER,
                "user_id": _text(user.get("user_id")),
                **(user.get("metadata") or {}),
                "pool": pool_name,
            },
        )
        if pool:
            in_pools += 1
        else:
            outside += 1
    return in_pools, outside


def _range_in(network: _Network, text: str) -> tuple[int, int] | None:
    """The first and last address of a ``first-last`` range text inside
    ``network``, as integers; ``None`` when ``text`` is no range of the
    network's family or holds none of it."""
    first_text, sep, last_text = text.replace(" ", "").partition("-")
    first, last = address_of(first_text), address_of(last_text)
    if not sep or first is None or last is None:
        return None
    if first.version != network.version or last.version != network.version:
        return None
    start = max(int(first), int(network.network_address))
    end = min(int(last), int(network.broadcast_address))
    return (start, end) if start <= end else None


def pool_scopes(pools: Iterable[dict[str, str]], taken: Sequence[int]) -> list[dict[str, Any]]:
    """Each IPv4 pool of ``pools`` (``vpn_pools``) of up to ``MAX_POOL_SIZE``
    addresses as a ``dhcp_scopes`` record: its "Range" inside its network
    when the table gives one, else the network's usable addresses (which
    addresses of a network a vendor hands out is rarely documented: the
    network and broadcast addresses are left out, as IPAM counts a subnet);
    used = the addresses of ``taken`` (``holding_addresses``) inside it."""
    scopes: list[dict[str, Any]] = []
    for pool in pools:
        network = ipaddress.ip_network(pool["cidr"])
        if network.version != 4 or network.num_addresses > MAX_POOL_SIZE:
            continue
        span = _range_in(network, _text(pool.get("range")))
        if span is None:
            first, last, size = usable_span(network)
            if size <= 0:
                continue
            span = (first, last)
        name, site = _text(pool.get("name")), _text(pool.get("site"))
        scopes.append(
            range_scope(
                subnet=pool["cidr"],
                name=f"VPN pool {name}".strip(),
                external_id=f"pool:{pool['cidr']}",
                start=str(ipaddress.ip_address(span[0])),
                end=str(ipaddress.ip_address(span[1])),
                taken=taken,
                metadata={"kind": "vpn_pool", "pool": name, **({"site": site} if site else {})},
            )
        )
    return scopes


def remote_access_use(
    users: Iterable[dict[str, Any]],
    pools: list[dict[str, str]],
    *,
    scoped: Iterable[dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    """The ``leases``, ``scopes`` and ``counts`` of a source whose connected
    users (``remote_user_leases``) and VPN pools (``vpn_pools``) are all it
    feeds. ``scoped``: the pools whose use is known (by default every pool;
    a pool of a gateway whose users were not read is not). ``None`` when the
    source has no VPN pool and no user with a tunnel address: no remote
    access to report, so no server is made for it."""
    leases: dict[str, dict[str, Any]] = {}
    networks = by_specificity((p["cidr"], _text(p.get("name"))) for p in pools)
    in_pools, outside = remote_user_leases(users, networks, leases)
    if not pools and not leases:
        return None
    scopes = pool_scopes(pools if scoped is None else scoped, holding_addresses(leases.values()))
    counts = {
        "remote_users": in_pools + outside,
        "in_pools": in_pools,
        "outside_pools": outside,
        "vpn_pools": len(scopes),
    }
    return {"leases": list(leases.values()), "scopes": scopes, "counts": counts}


def kept_scopes(
    stored: Iterable[dict[str, Any]], leases: Sequence[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The scopes a collection that did not read the pools keeps:
    ``stored`` (the server's ``dhcp_scopes`` rows) as records again, used =
    the addresses of ``leases`` that hold theirs inside each; and ``leases``
    with each one that names no scope placed in the most specific kept scope
    holding its address. A stored row that is no range is dropped."""
    taken = holding_addresses(leases)
    scopes: list[dict[str, Any]] = []
    for row in stored:
        meta = row.get("metadata")
        if meta is None:
            try:
                meta = json.loads(row.get("metadata_json") or "{}")
            except ValueError:
                meta = {}
        try:
            ipaddress.ip_network(_text(row.get("subnet")))
            scopes.append(
                range_scope(
                    subnet=_text(row.get("subnet")),
                    name=_text(row.get("name")),
                    external_id=_text(row.get("external_id")),
                    start=_text(row.get("range_start")),
                    end=_text(row.get("range_end")),
                    taken=taken,
                    metadata=meta if isinstance(meta, dict) else {},
                )
            )
        except ValueError:
            continue
    networks = by_specificity((s["subnet"], _text(s["metadata"].get("pool"))) for s in scopes)
    placed: list[dict[str, Any]] = []
    for lease in leases:
        address = address_of(lease.get("address"))
        if address is not None and not lease.get("scope_subnet"):
            pool, name = holder(address, networks)
            if pool:
                lease = {**lease, "scope_subnet": pool, "metadata": {**(lease.get("metadata") or {}), "pool": name}}
        placed.append(lease)
    return scopes, placed


def remote_user_rows(counts: dict[str, int]) -> list[tuple[str, Any]]:
    """The count rows of a remote access source's "IPAM addresses in use"
    section (``remote_access_use`` counts)."""
    return [
        ("Connected users' tunnel addresses", counts["remote_users"]),
        ("In a VPN pool", counts["in_pools"]),
        ("In no listed VPN pool", counts["outside_pools"] or ""),
        ("VPN pools tracked", counts["vpn_pools"]),
    ]
