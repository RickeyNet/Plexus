"""Palo Alto Panorama addresses in use: the GlobalProtect users' virtual IPs
as the leases, and the gateways' IP pools as the scopes, of the Panorama's
IPAM DHCP server.

The lease feed (``netcontrol.routes.lease_feed``, feed ``PANORAMA``) stores
what ``address_use`` returns as the leases and scopes of the Panorama's
collection-fed DHCP server (provider ``panorama``, found by ``source_key``:
``panorama:<Panorama serial>``, else its address); the shared records and
rules are those of ``netcontrol.integrations.address_use``. Pure: no
database, no network.

A connected user's tunnel address is the ``virtual-ip`` of their entry in
``show global-protect-gateway current-user`` (the "Show and Manage
GlobalProtect Users (API)" use case of the PAN-OS XML API), read from each
firewall (``state[serial]["gp_users"]``): an ``active`` lease named after
the user's computer, with the user (``domain\\user``, as the user directory
names them) as ``client_id`` and the firewall's box in ``metadata``, in the
most specific pool of the firewalls' "VPN address pools" tables, else
outside every pool (an address a RADIUS server assigns is still in use).
Each IPv4 pool of a box (a firewall or an HA pair) whose every
GlobalProtect firewall was read is a scope: the pool (a network's usable
addresses, or its range), used = the leases in it.

Who is connected is read per firewall: a firewall whose current users were
not read (the **GlobalProtect** option off, the firewall not connected to
Panorama, or the command refused) adds no lease, and its box's pools no
scope (an HA pair's users are on its active member); with no firewall read,
``address_use`` answers ``None`` and the stored leases stay. An IPv6
virtual address is not read.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from netcontrol.integrations.address_use import remote_access_use, remote_user_rows, vpn_pools
from netcontrol.integrations.panorama.collector import entries
from netcontrol.integrations.panorama.normalize import PANORAMA_NODE_ID, _dict, _gp_directory_entry, _text


def source_key(raw: dict, snapshot: dict) -> str:
    """The stable id of the Panorama's IPAM DHCP server (its ``base_url``):
    ``panorama:<serial>``, else its address; ``""`` when the collection names
    neither."""
    info = _dict(raw.get("panorama"))
    ident = _text(info.get("serial")) or _text(info.get("url")).removeprefix("https://").rstrip("/")
    return f"panorama:{ident}" if ident else ""


def connected_users(raw: dict, snapshot: dict) -> tuple[list[dict[str, Any]], set[str]] | None:
    """The virtual IP of every GlobalProtect user connected to a firewall
    whose current users were read, as ``address_use.remote_user_leases``
    takes them, and the sites (boxes) whose every GlobalProtect firewall was
    read (an HA pair's users are on its active member: with one member not
    read, the box's pool use is not known); ``None`` when no firewall's
    users were read."""
    state = _dict(raw.get("state"))
    read = [serial for serial, found in state.items() if isinstance(found, dict) and "gp_users" in found]
    if not read:
        return None
    site_of = {_text(n.get("id")): _text(n.get("site")) for n in snapshot.get("nodes") or [] if isinstance(n, dict)}
    names = {_text(s.get("id")): _text(s.get("name")) for s in snapshot.get("sites") or [] if isinstance(s, dict)}
    # Each firewall's GlobalProtect users node ("u:<serial>") is in its box's site.
    gp_sites = {node_id[2:]: site for node_id, site in site_of.items() if node_id.startswith("u:") and site}
    unread = {site for serial, site in gp_sites.items() if serial not in read}
    sites = {site for serial, site in gp_sites.items() if serial in read} - unread
    reference = datetime.now(UTC)
    users: list[dict[str, Any]] = []
    for serial in read:
        site = gp_sites.get(serial, "")
        for user in entries(state[serial].get("gp_users")):
            entry = _gp_directory_entry(user, connected=True, reference=reference)
            if entry is None:
                continue
            users.append({**entry, "address": _text(user.get("virtual-ip")), "metadata": {"site": names.get(site, "")}})
    return users, sites


def address_use(raw: dict, snapshot: dict) -> dict[str, Any] | None:
    """The ``leases``, ``scopes``, ``counts`` and the Panorama node's section
    rows (``panels``) of one collection; ``None`` when no firewall's users
    were read, or the firewalls have neither an IP pool nor a connected
    user with a virtual IP."""
    read = connected_users(raw, snapshot)
    if read is None:
        return None
    users, sites = read
    pools = vpn_pools(snapshot)
    found = remote_access_use(users, pools, scoped=[p for p in pools if p["site_id"] in sites])
    if found is None:
        return None
    found["panels"] = [{"node_id": PANORAMA_NODE_ID, "rows": remote_user_rows(found["counts"])}]
    return found
