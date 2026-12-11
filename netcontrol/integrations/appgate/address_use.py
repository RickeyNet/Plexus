"""Appgate SDP addresses in use: the connected users' tunnel addresses as the
leases, and the collective's IP pools as the scopes, of its IPAM DHCP server.

The lease feed (``netcontrol.routes.lease_feed``, feed ``APPGATE``) stores
what ``address_use`` returns as the leases and scopes of the collective's
collection-fed DHCP server (provider ``appgate``, found by ``source_key``:
``appgate:<collective ID>``, else the Controller's address); the shared
records and rules are those of ``netcontrol.integrations.address_use``.
Pure: no database, no network.

A connected session's tunnel addresses are its ``tunIPv4`` and ``tunIPv6``
system claims, which Appgate's "claims in detail" describes as "the IP
address allocated to the user from one of [the collective's] IP pools"; they
are read from the session's access details (``/session-info/{dn}``,
``normalize.system_claim``). Each is an ``active`` lease named after the
device's hostname, with the user as ``client_id``, in the most specific pool
of the collective's "VPN address pools" table (each IP pool range as the
networks it covers), else outside every pool. Each IPv4 pool is a scope:
the pool's range inside that network, used = the leases in it.

Who is connected is read when the active session list was
(``sessions_source`` ``active-sessions``: an older Controller's on-boarded
device list says nothing of connections) and, when anyone is connected,
their access details too (the **Session details** option): otherwise
``address_use`` answers ``None`` and the stored leases stay. A session
whose details were not read (past ``MAX_SESSION_DETAILS``, or refused) has
no address here.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.address_use import remote_access_use, remote_user_rows, vpn_pools
from netcontrol.integrations.appgate.normalize import (
    COLLECTIVE_NODE_ID,
    _dict,
    _dicts,
    _text,
    gateway_entries,
    session_identity,
    system_claim,
    user_identity,
)

# The system claims that hold a session's tunnel addresses.
TUNNEL_CLAIMS = ("tunIPv4", "tunIPv6")


def source_key(raw: dict, snapshot: dict) -> str:
    """The stable id of the collective's IPAM DHCP server (its ``base_url``):
    ``appgate:<collective ID>``, else its Controller's address; ``""`` when
    the collection names neither."""
    collective = _dict(raw.get("collective"))
    ident = _text(collective.get("collective_id")) or _text(collective.get("controller"))
    return f"appgate:{ident}" if ident else ""


def connected_users(raw: dict) -> list[dict[str, Any]] | None:
    """Every tunnel address of every connected session, as
    ``address_use.remote_user_leases`` takes them; ``None`` when who is
    connected, or their access details, were not read."""
    sessions = raw.get("sessions")
    if _text(raw.get("sessions_source")) != "active-sessions" or not isinstance(sessions, list):
        return None
    details = raw.get("session_details")
    if sessions and not isinstance(details, dict):
        return None
    users: list[dict[str, Any]] = []
    for session in _dicts(sessions):
        dn = _text(session.get("distinguishedName"))
        detail = _dict(details.get(dn)) if isinstance(details, dict) and dn in details else None
        who = session_identity(session, detail)
        entries = list(gateway_entries(detail).values())
        for claim in TUNNEL_CLAIMS:
            address = system_claim(entries, claim)
            if address:
                users.append(
                    {
                        **user_identity(who["username"], who["provider"], dn),
                        "device": who["hostname"] or who["device"],
                        "address": address,
                    }
                )
    return users


def address_use(raw: dict, snapshot: dict) -> dict[str, Any] | None:
    """The ``leases``, ``scopes``, ``counts`` and the collective node's
    section rows (``panels``) of one collection; ``None`` when who is
    connected was not read, or the collective has neither an IP pool nor a
    connected user with a tunnel address."""
    users = connected_users(raw)
    if users is None:
        return None
    found = remote_access_use(users, vpn_pools(snapshot))
    if found is None:
        return None
    found["panels"] = [{"node_id": COLLECTIVE_NODE_ID, "rows": remote_user_rows(found["counts"])}]
    return found
