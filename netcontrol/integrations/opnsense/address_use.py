"""OPNsense addresses in use: the connected OpenVPN clients' tunnel addresses
as the leases, and the OpenVPN tunnel networks as the scopes, of the
firewall's OpenVPN IPAM DHCP server.

The lease feed (``netcontrol.routes.lease_feed``, feed ``OPNSENSE``) stores
what ``address_use`` returns as the leases and scopes of a collection-fed
DHCP server of the firewall's own (provider ``opnsense``, found by
``source_key``: ``opnsense:openvpn:<API address>``). It is not the server
that holds the firewall's DHCP leases
(``netcontrol.routes.opnsense_collection.sync_clients``, found by the bare
API address): that one is replaced only when the DHCP leases were read, this
one only when the OpenVPN status was, so a failed read of either never drops
the other's rows. The shared records and rules are those of
``netcontrol.integrations.address_use``. Pure: no database, no network.

A connected client is a row of ``openvpn/service/search_sessions`` of a
server instance with ``is_client`` set. Its virtual address (and virtual
IPv6 address) is an ``active`` lease with the user name (else the
certificate's common name) as ``client_id`` and the server instance in
``metadata``, in the most specific OpenVPN tunnel network, else outside
every pool. An OpenVPN client instance (the firewall dials out) is a tunnel,
not a user: its address is the firewall's own.

The pools are the OpenVPN networks ``config.xml`` holds (``raw["vpn_pools"]``
of type OpenVPN, see ``vpn_pools``). Each IPv4 one is a scope, also when it
is an assigned interface's connected subnet. Without ``config.xml`` (the
**Config backup** option off, or the download failed) the pools were not
read: ``scopes`` is ``None``, and the lease feed keeps the stored scopes and
counts their use again. WireGuard and IPsec mobile pools are no scopes and
hold no lease: the firewall lists no user with an address for them.

Who is connected is read when the OpenVPN status was (``raw["openvpn"]`` a
list): with **VPN tunnels** off, or the call refused, ``address_use``
answers ``None`` and the stored leases stay. For a firewall whose status
was read and shows no OpenVPN server, pool or client it answers an empty
result with ``new_server`` ``False``: no server is made for it, and a server
an earlier collection made is emptied (the last OpenVPN server and pool were
removed from the firewall, so its stored leases are no longer in use).
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.address_use import (
    by_specificity,
    pool_scopes,
    remote_user_leases,
    remote_user_rows,
)
from netcontrol.integrations.dhcp_pools import holding_addresses
from netcontrol.integrations.opnsense.normalize import DEVICE_NODE_PREFIX, _dicts, _text, openvpn_ident
from netcontrol.integrations.opnsense.vpn_pools import TYPE_OPENVPN, pool_networks

POOLS_NOT_READ = "Not read (no config.xml): those of an earlier collection are kept"


def source_key(raw: dict, snapshot: dict) -> str:
    """The stable id of the firewall's OpenVPN IPAM DHCP server (its
    ``base_url``): ``opnsense:openvpn:<API address>``; ``""`` when the
    collection names no address."""
    firewall = raw.get("firewall")
    url = _text(firewall.get("base_url") if isinstance(firewall, dict) else "")
    host = url.removeprefix("https://").removeprefix("http://").rstrip("/")
    return f"opnsense:openvpn:{host}" if host else ""


def _server_rows(raw: dict) -> list[dict] | None:
    """The OpenVPN status rows of server instances; ``None`` when the status
    was not read."""
    rows = raw.get("openvpn")
    if not isinstance(rows, list):
        return None
    return [row for row in _dicts(rows) if _text(row.get("type")) == "server"]


def connected_users(raw: dict) -> list[dict[str, Any]] | None:
    """The tunnel addresses of every client connected to an OpenVPN server,
    as ``address_use.remote_user_leases`` takes them; ``None`` when the
    OpenVPN status was not read."""
    rows = _server_rows(raw)
    if rows is None:
        return None
    users: list[dict[str, Any]] = []
    for row in rows:
        if not row.get("is_client"):
            continue
        common_name = _text(row.get("common_name"))
        name = _text(row.get("username")) or common_name
        server = _text(row.get("description")) or f"OpenVPN server {openvpn_ident(row)}".strip()
        for key in ("virtual_address", "virtual_ipv6_address"):
            if _text(row.get(key)):
                users.append(
                    {
                        "name": name,
                        "address": row.get(key),
                        "device": common_name if common_name != name else "",
                        "metadata": {"server": server},
                    }
                )
    return users


def openvpn_pools(raw: dict) -> list[dict[str, str]] | None:
    """The OpenVPN tunnel networks of config.xml, each once, as
    ``address_use.pool_scopes`` takes them; ``None`` when config.xml was not
    read."""
    pools = raw.get("vpn_pools")
    if not isinstance(pools, list):
        return None
    found: dict[str, dict[str, str]] = {}
    for pool in _dicts(pools):
        if _text(pool.get("type")) != TYPE_OPENVPN:
            continue
        for cidr in pool_networks(_text(pool.get("cidr"))):
            found.setdefault(cidr, {"cidr": cidr, "name": _text(pool.get("name")), "range": "", "site": ""})
    return list(found.values())


def _firewall_id(snapshot: dict) -> str:
    for node in snapshot.get("nodes") or []:
        if isinstance(node, dict) and node.get("kind") == "appliance":
            if _text(node.get("id")).startswith(DEVICE_NODE_PREFIX):
                return _text(node.get("id"))
    return ""


def address_use(raw: dict, snapshot: dict) -> dict[str, Any] | None:
    """The ``leases``, ``scopes`` (``None``: the pools were not read, the
    stored ones are kept), ``counts`` and the firewall node's section rows
    (``panels``) of one collection; ``None`` when the OpenVPN status was not
    read. ``new_server`` is ``False`` when the firewall has no OpenVPN server,
    pool or connected client: the lease feed then makes no server for it, and
    only empties one it already has."""
    users = connected_users(raw)
    if users is None:
        return None
    pools = openvpn_pools(raw)
    leases: dict[str, dict[str, Any]] = {}
    networks = by_specificity((p["cidr"], p["name"]) for p in pools or [])
    in_pools, outside = remote_user_leases(users, networks, leases)
    nothing = not pools and not leases and not _server_rows(raw)
    scopes = pool_scopes(pools, holding_addresses(leases.values())) if pools is not None else None
    counts = {
        "remote_users": in_pools + outside,
        "in_pools": in_pools,
        "outside_pools": outside,
        "vpn_pools": len(scopes or []),
    }
    rows = remote_user_rows(counts)
    if scopes is None:
        # Which pool an address is in is not known either: the feed says.
        rows = [rows[0], ("VPN pools tracked", POOLS_NOT_READ)]
    return {
        "leases": list(leases.values()),
        "scopes": scopes,
        "new_server": not nothing,
        "counts": counts,
        "panels": [{"node_id": _firewall_id(snapshot), "rows": rows}],
    }
