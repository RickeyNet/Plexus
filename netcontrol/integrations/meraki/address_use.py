"""Meraki client VPN addresses in use: the online clients inside an MX's
client VPN pools as the leases, and those pools as the scopes, of the
organization's IPAM DHCP server.

The lease feed (``netcontrol.routes.lease_feed``, feed ``MERAKI``) stores
what ``address_use`` returns as the leases and scopes of the organization's
collection-fed DHCP server (provider ``meraki``, found by ``source_key``:
``meraki:<organization ID>``); the shared records and rules are those of
``netcontrol.integrations.address_use``. Pure: no database, no network.
Not part of the offline path tracer (``pathtrace.offline.MODULES``): no
module of it imports this one.

The Dashboard API has no list of the users connected to an MX's Client VPN
or AnyConnect VPN. Meraki's "Verifying a Successful Client VPN Connection"
says the clients connected to client VPN are in the network's client list,
which ``GET /networks/{networkId}/clients`` returns (the collection's
**Clients** option, the last day): ``ip`` ("The IP address of the client"),
``status`` (``Online`` or ``Offline``), ``user``, ``description``, ``mac``.
Its ``recentDeviceConnection`` is ``Wired`` or ``Wireless`` only, so nothing
marks a client VPN client: a client is taken as one when its ``ip`` lies in
a client VPN pool of its own network (the site's "VPN address pools" table,
``normalize.client_vpn_pools``), and as holding that address while its
``status`` is ``Online`` (an offline client's address is back in the pool).
Each is an ``active`` lease named after the client's description, with its
user as ``client_id`` (else the description, else the MAC). Each IPv4 pool
of a network whose clients were read is a scope: its usable addresses (the
pool's network less its network and broadcast addresses), used = the
leases in it.

``address_use`` answers ``None`` when no network with a client VPN pool had
its clients read (the option off, or the calls refused), so the stored
leases stay, and when the organization has no client VPN pool at all.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.address_use import (
    address_of as _address,
    by_specificity,
    holder,
    remote_access_use,
    vpn_pools,
)
from netcontrol.integrations.meraki.clients import normalize_mac


def _text(value: Any) -> str:
    return str(value or "").strip()


def source_key(raw: dict, snapshot: dict) -> str:
    """The stable id of the organization's IPAM DHCP server (its
    ``base_url``): ``meraki:<organization ID>``; ``""`` when the snapshot
    names no organization."""
    org = _text((snapshot.get("org") or {}).get("id"))
    return f"meraki:{org}" if org else ""


def _client_vpn_users(clients: list, pools: list[dict[str, str]], network: str) -> list[dict[str, Any]]:
    """The online clients of one network whose address lies in one of its
    client VPN ``pools``, as ``address_use.remote_user_leases`` takes them."""
    networks = by_specificity((p["cidr"], p["name"]) for p in pools)
    users: list[dict[str, Any]] = []
    for client in clients:
        if not isinstance(client, dict) or _text(client.get("status")).lower() != "online":
            continue
        address = _address(client.get("ip"))
        if address is None or not holder(address, networks)[0]:
            continue
        description, user = _text(client.get("description")), _text(client.get("user"))
        users.append(
            {
                "address": str(address),
                "name": user or description or normalize_mac(client.get("mac")),
                "user_id": _text(client.get("id")),
                "device": description,
                "mac": client.get("mac"),
                "metadata": {"network": network},
            }
        )
    return users


def address_use(raw: dict, snapshot: dict) -> dict[str, Any] | None:
    """The ``leases``, ``scopes``, ``counts`` and the section rows of each
    network with a client VPN pool whose clients were read (``panels``, on
    the network's site); ``None`` when there is no such network."""
    pools = vpn_pools(snapshot)
    by_site: dict[str, list[dict[str, str]]] = {}
    for pool in pools:
        if pool["site_id"]:
            by_site.setdefault(pool["site_id"], []).append(pool)
    details = raw.get("networks_detail") or {}
    users: list[dict[str, Any]] = []
    scoped: list[dict[str, str]] = []
    read: list[str] = []
    for site_id, site_pools in by_site.items():
        clients = (details.get(site_id) or {}).get("clients") if isinstance(details, dict) else None
        if not isinstance(clients, list):
            continue
        read.append(site_id)
        scoped += site_pools
        users += _client_vpn_users(clients, site_pools, site_pools[0]["site"] or site_id)
    if not read:
        return None
    found = remote_access_use(users, pools, scoped=scoped)
    if found is None:
        return None
    site_of = {p["cidr"]: p["site_id"] for p in scoped}
    panels = []
    for site_id in read:
        held = sum(1 for lease in found["leases"] if site_of.get(lease["scope_subnet"]) == site_id)
        tracked = sum(1 for scope in found["scopes"] if site_of.get(scope["subnet"]) == site_id)
        rows = [("Online clients in a client VPN pool", held), ("Client VPN pools tracked", tracked)]
        panels.append({"site_id": site_id, "rows": rows})
    found["panels"] = panels
    return found
