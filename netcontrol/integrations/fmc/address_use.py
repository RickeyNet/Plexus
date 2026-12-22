"""Cisco FMC addresses in use: the remote access VPN sessions' assigned
addresses as the leases, and the FTDs' address pools as the scopes, of the
FMC's IPAM DHCP server.

The lease feed (``netcontrol.routes.lease_feed``, feed ``FMC``) stores what
``address_use`` returns as the leases and scopes of the FMC's
collection-fed DHCP server (provider ``fmc``, found by ``source_key``:
``fmc:<FMC address>/<domain UUID>``: the Global domain's UUID is the same
on every FMC); the shared records and rules are those of
``netcontrol.integrations.address_use``. Pure: no database, no network.

A session's tunnel addresses are its assigned IPv4 and IPv6 addresses
(``normalize.assigned_addresses``): ``Assigned IP`` and ``Assigned IPv6``
of ``show vpn-sessiondb detail``, ``assignedIpV4`` / ``assignedIpV6`` of
Cisco's RaVpnSession schema. Each is an ``active`` lease with the user as
``client_id`` and hostname (a session names no client hostname) and the
headend in ``metadata``, in the most specific pool of the FTDs' "VPN
address pools" tables, else outside every pool (an address from RADIUS or a
DHCP relay is still in use; IPv6 pools are not listed). Each IPv4 pool is a
scope: its range (``ipAddressRange``) inside its network, used = the leases
in it.

Who is connected is read when the sessions were (``health/ravpnsessions``,
else ``show vpn-sessiondb`` through the device command relay): with the
**Connected users** option off, or both refused, ``address_use`` answers
``None`` and the stored leases stay. When only some headends answered the
relay, the pools of the others count no user.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.address_use import remote_access_use, remote_user_rows, vpn_pools
from netcontrol.integrations.fmc.normalize import (
    FMC_NODE_ID,
    _dict,
    _dicts,
    _text,
    assigned_addresses,
    session_fields,
)


def source_key(raw: dict, snapshot: dict) -> str:
    """The stable id of the FMC's IPAM DHCP server (its ``base_url``):
    ``fmc:<FMC address>/<domain UUID>``; ``""`` when the collection names no
    FMC address."""
    fmc = _dict(raw.get("fmc"))
    host = _text(fmc.get("url")).removeprefix("https://").removeprefix("http://").rstrip("/")
    domain = _text(fmc.get("domain_uuid"))
    return f"fmc:{host}/{domain}" if host and domain else f"fmc:{host}" if host else ""


def connected_users(raw: dict) -> list[dict[str, Any]] | None:
    """Every assigned address of every session, as
    ``address_use.remote_user_leases`` takes them; ``None`` when the
    sessions were not read."""
    sessions = raw.get("sessions")
    if not isinstance(sessions, list):
        return None
    users: list[dict[str, Any]] = []
    for session in _dicts(sessions):
        device = _dict(session.get("device"))
        headend = _text(device.get("name")) or _text(session.get("deviceName"))
        name = session_fields(session)["user"]
        for address in assigned_addresses(session):
            users.append({"name": name, "address": address, "metadata": {"headend": headend}})
    return users


def address_use(raw: dict, snapshot: dict) -> dict[str, Any] | None:
    """The ``leases``, ``scopes``, ``counts`` and the FMC node's section rows
    (``panels``) of one collection; ``None`` when the sessions were not read,
    or the FMC has neither an address pool nor a session with an address."""
    users = connected_users(raw)
    if users is None:
        return None
    found = remote_access_use(users, vpn_pools(snapshot))
    if found is None:
        return None
    found["panels"] = [{"node_id": FMC_NODE_ID, "rows": remote_user_rows(found["counts"])}]
    return found
