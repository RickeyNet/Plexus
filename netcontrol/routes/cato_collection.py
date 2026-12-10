"""
cato_collection.py -- What a Cato collection stores besides its snapshot.

Called by the source build (``netcontrol.routes.meraki_topology``) after a
Cato account was collected and its snapshot built, before the snapshot is
stored:

  - ``store_address_use``: the addresses in use the collection read (the
    connected remote users' VPN IPs inside a VPN pool, the SDP static IP
    allocations, every site's known and static hosts) and the ranges they
    fill (each site range with a DHCP range of its own, each VPN pool)
    replace the leases and scopes of the account's ``dhcp_servers`` row
    (provider ``cato``, matched by ``cato:<account id>`` and created on
    first use; ``netcontrol.integrations.cato.address_use`` builds them).
    IPAM counts the leases as addresses seen in use, and the DHCP pool
    monitoring tracks the scopes' fill (``dhcp_pools.record_server_scopes``,
    which raises the ``dhcp_pool`` alerts). Nothing changes when neither
    the users nor the site configuration were collected, nor when the
    server is disabled in IPAM. The Cato Cloud's "IPAM addresses in use"
    section says what was stored.

The bundled sample account stores nothing here (its build does not call
this module), and deleting a source leaves its server in IPAM, where it can
be deleted: as for an OPNsense firewall's server.

Best-effort: a failure is logged by its exception type and the collection
is stored anyway.
"""

from __future__ import annotations

from typing import Any

import routes.database as db

from netcontrol.dhcp_pools import record_server_scopes
from netcontrol.integrations.cato.address_use import address_use
from netcontrol.integrations.cato.normalize import CLOUD_NODE_ID
from netcontrol.integrations.meraki.normalize import _add, kv_section
from netcontrol.routes.dhcp_adapters import DHCP_PROVIDER_CATO, collection_fed_server
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.cato")

SECTION_ADDRESS_USE = "IPAM addresses in use"
LEASE_SERVER_NOTES = (
    "Addresses in use collected by the Cato topology source of this account (connected remote users in a VPN "
    "pool, SDP static IP allocations, site known and static hosts) and the site DHCP ranges and VPN pools they "
    "fill; replaced on every collection. Disable this server to stop storing them."
)


def lease_server_key(raw: dict) -> str:
    """The ``base_url`` the account's DHCP server is found by (``""``: the
    collection names no account)."""
    account = str((raw.get("account") or {}).get("id") or "").strip()
    return f"cato:{account}" if account else ""


def _lease_server_name(snapshot: dict, raw: dict) -> str:
    name = str((snapshot.get("org") or {}).get("name") or (raw.get("account") or {}).get("name") or "").strip()
    return f"{name or 'Cato account'} (Cato)"


async def _lease_server(snapshot: dict, raw: dict) -> dict | None:
    """The ``dhcp_servers`` row (provider ``cato``) of this account, created
    on first use and renamed when the source is; ``None`` when the
    collection names no account."""
    base_url = lease_server_key(raw)
    if not base_url:
        return None
    return await collection_fed_server(
        provider=DHCP_PROVIDER_CATO,
        base_url=base_url,
        name=_lease_server_name(snapshot, raw),
        notes=LEASE_SERVER_NOTES,
        created_by="cato-collection",
    )


def _cloud(snapshot: dict) -> dict | None:
    return next((n for n in snapshot.get("nodes") or [] if isinstance(n, dict) and n.get("id") == CLOUD_NODE_ID), None)


async def store_address_use(raw: dict, snapshot: dict) -> dict[str, Any] | None:
    """Replace the leases and scopes of the account's ``cato`` DHCP server
    with this collection's (``address_use``), then store the scopes as DHCP
    pools. ``None`` when nothing was collected to store; else
    ``leases_stored`` (``None``: not stored) and ``dhcp_server_id``."""
    found = address_use(raw, snapshot)
    if found is None:
        return None
    counts = found["counts"]
    result: dict[str, Any] = {"leases_stored": None, "scopes_stored": None, "dhcp_server_id": None}
    try:
        server = await _lease_server(snapshot, raw)
        if server is None:
            text = "Not stored: the collection names no account"
        elif not server.get("enabled"):
            text = f"Not stored: DHCP server '{server.get('name')}' is disabled in IPAM"
        else:
            stored = await db.replace_dhcp_server_snapshot(
                int(server["id"]),
                scopes=found["scopes"],
                leases=found["leases"],
                sync_status="success",
                sync_message=f"Cato collection: {len(found['leases'])} addresses, {len(found['scopes'])} ranges",
            )
            result.update(leases_stored=stored["leases"], scopes_stored=stored["scopes"], dhcp_server_id=server["id"])
            text = f"{stored['leases']} addresses and {stored['scopes']} ranges in DHCP server '{server.get('name')}'"
            await record_server_scopes(int(server["id"]))
    except Exception as exc:  # noqa: BLE001 - the snapshot is stored anyway
        LOGGER.warning("cato: addresses in use not stored: %s", type(exc).__name__)
        text = "Not stored: see the server log"
    cloud = _cloud(snapshot)
    if cloud is not None:
        rows: list[tuple[str, Any]] = [
            ("Remote users in a VPN pool", counts["remote_users"]),
            ("Remote users in no known pool (not stored)", counts["outside_pools"] or ""),
            ("SDP static IP allocations", counts["static_allocations"]),
            ("Site known hosts", counts["known_hosts"]),
            ("Site static hosts", counts["static_hosts"]),
            ("Site DHCP ranges", counts["site_ranges"]),
            ("VPN pools", counts["vpn_pools"]),
            ("IPAM DHCP server", text),
            ("Source", "Cato API"),
        ]
        _add(cloud["sections"], kv_section(SECTION_ADDRESS_USE, rows))
    return result


async def after_collection(raw: dict, snapshot: dict, org_ref: int) -> None:
    """Store what a collection of Cato source ``org_ref`` feeds besides its
    snapshot. Never raises."""
    try:
        await store_address_use(raw, snapshot)
    except Exception as exc:  # noqa: BLE001 - the snapshot is stored anyway
        LOGGER.warning("cato: addresses in use of source %s not stored: %s", org_ref, type(exc).__name__)
