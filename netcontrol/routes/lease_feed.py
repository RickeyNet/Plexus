"""
lease_feed.py -- The lease feed: a topology collection's addresses in use, stored in IPAM.

Called by the source build (``netcontrol.routes.meraki_topology``
``_run_build``) after a collection's snapshot was built, before it is stored
(``after_collection``). For a source with a feed (``FEEDS``: Cato accounts,
Appgate collectives, Cisco FMCs, Palo Alto Panoramas, Meraki organizations,
OPNsense firewalls' OpenVPN servers)
the vendor's pure builder (``netcontrol.integrations.<vendor>.address_use``,
see ``netcontrol.integrations.address_use``) turns what the collection found
in use into DHCP leases and scopes, and ``store_address_use``:

  - finds or creates the source's collection-fed ``dhcp_servers`` row
    (``dhcp_adapters.collection_fed_server``): provider = the topology
    provider, ``base_url`` = ``<provider>:<stable id of the source>`` (the
    feed's ``key``), named ``<source name> (<vendor>)`` and renamed with the
    source;
  - replaces its leases and scopes (``replace_dhcp_server_snapshot``),
    unless the server is disabled in IPAM; a builder that read who is
    connected but not the pools answers ``scopes`` ``None``, and the stored
    scopes are kept with their use counted again (``address_use.kept_scopes``);
  - stores the scopes as DHCP pools (``dhcp_pools.record_server_scopes``,
    which raises the ``dhcp_pool`` alerts);
  - adds an "IPAM addresses in use" section saying what was stored to the
    nodes or sites the builder names (``panels``).

IPAM counts the leases as addresses seen in use with no change of its own.
Nothing changes when the builder answers ``None`` (who is connected was not
read). A builder that read it and found nothing to make a server for
answers ``new_server`` ``False``: a server an earlier collection made is
emptied, and none is made. The bundled sample sources store nothing (their builds do not run
``_run_build``), and deleting a source leaves its server in IPAM, where it
can be deleted. Best-effort: a failure is logged by its exception type and
the collection is stored anyway.

An OPNsense firewall has two collection-fed servers of provider
``opnsense``, each replaced only when its own read answered: the DHCP
leases' (``netcontrol.routes.opnsense_collection.sync_clients``, found by
the firewall's API address, replaced when the DHCP leases were read) and
this feed's (``OPNSENSE``, found by ``opnsense:openvpn:<API address>``,
named ``<source name> (OPNsense OpenVPN)``, replaced when the OpenVPN
status was read). ``opnsense_collection.after_collection`` calls
``after_collection`` here for it, after ``sync_clients``. WireGuard and
IPsec mobile pools have no user list and feed nothing.

A new vendor: its pure builder on ``netcontrol.integrations.address_use``
(``vpn_pools``, ``remote_user_leases``, ``pool_scopes``,
``remote_access_use``), a ``Feed`` in ``FEEDS``, and its provider in
``dhcp_adapters.LEASE_FEED_PROVIDERS``, ``dhcp_pools.SOURCE_LABELS`` and
``COLLECTION_FED_PROVIDERS`` of the frontend's ``pages/Ipam/helpers.ts``; a
new ``metadata.source`` of a lease gets its words in ``LEASE_HOLDER_WORDS``
there. Tests: ``tests/test_vpn_pool_address_use.py``,
``tests/test_cato_address_use.py``, ``tests/test_opnsense_openvpn_address_use.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import routes.database as db

from netcontrol.dhcp_pools import record_server_scopes
from netcontrol.integrations.address_use import kept_scopes
from netcontrol.integrations.appgate import address_use as appgate_use
from netcontrol.integrations.cato import address_use as cato_use
from netcontrol.integrations.fmc import address_use as fmc_use
from netcontrol.integrations.meraki import address_use as meraki_use
from netcontrol.integrations.meraki.normalize import _add, kv_section
from netcontrol.integrations.opnsense import address_use as opnsense_use
from netcontrol.integrations.panorama import address_use as panorama_use
from netcontrol.routes.dhcp_adapters import collection_fed_server
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.lease_feed")

SECTION_ADDRESS_USE = "IPAM addresses in use"


@dataclass(frozen=True)
class Feed:
    """A source kind whose collections feed IPAM.

    ``provider``: the topology provider, also the DHCP server's provider.
    ``label``: the vendor as the server's name and the logs say it.
    ``kind``: what the collection names the source by ("account").
    ``build(raw, snapshot)``: the pure builder (``None``: nothing to change;
    its ``scopes`` ``None``: the pools were not read, the stored scopes stay;
    its ``new_server`` ``False``: only a server that exists is replaced).
    ``key(raw, snapshot)``: the stable id the server is found by (``""``:
    none). ``source``: the section's Source row.
    """

    provider: str
    label: str
    kind: str
    notes: str
    source: str
    build: Callable[[dict, dict], dict[str, Any] | None]
    key: Callable[[dict, dict], str]


def _notes(what: str) -> str:
    return (
        f"Addresses in use collected by the topology source of this {what}; replaced on every collection. "
        "Disable this server to stop storing them."
    )


CATO = Feed(
    provider="cato",
    label="Cato",
    kind="account",
    notes=(
        "Addresses in use collected by the Cato topology source of this account (connected remote users in a VPN "
        "pool, SDP static IP allocations, site known and static hosts) and the site DHCP ranges and VPN pools they "
        "fill; replaced on every collection. Disable this server to stop storing them."
    ),
    source="Cato API",
    build=cato_use.address_use,
    key=cato_use.source_key,
)
APPGATE = Feed(
    provider="appgate",
    label="Appgate SDP",
    kind="collective",
    notes=_notes("Appgate collective (the connected users' tunnel addresses and the IP pools they fill)"),
    source="Appgate Controller API: the tunIPv4 and tunIPv6 claims of each connected session",
    build=appgate_use.address_use,
    key=appgate_use.source_key,
)
FMC = Feed(
    provider="fmc",
    label="Cisco FMC",
    kind="FMC",
    notes=_notes("FMC (the remote access VPN sessions' assigned addresses and the address pools they fill)"),
    source="FMC: the assigned IPv4 and IPv6 address of each remote access VPN session",
    build=fmc_use.address_use,
    key=fmc_use.source_key,
)
PANORAMA = Feed(
    provider="panorama",
    label="Palo Alto Panorama",
    kind="Panorama",
    notes=_notes("Panorama (the GlobalProtect users' virtual IPs and the gateway IP pools they fill)"),
    source="Panorama: the virtual IP of each GlobalProtect current user",
    build=panorama_use.address_use,
    key=panorama_use.source_key,
)
MERAKI = Feed(
    provider="meraki",
    label="Meraki",
    kind="organization",
    notes=_notes("Meraki organization (the online clients inside an MX's client VPN pool and the pools they fill)"),
    source="Meraki Dashboard API: the online clients of the network inside its client VPN pools",
    build=meraki_use.address_use,
    key=meraki_use.source_key,
)
OPNSENSE = Feed(
    provider="opnsense",
    label="OPNsense OpenVPN",
    kind="firewall",
    notes=_notes(
        "OPNsense firewall (the connected OpenVPN clients' tunnel addresses and the OpenVPN tunnel networks they "
        "fill; the firewall's DHCP leases are in its other server)"
    ),
    source="OPNsense API: the virtual address of each connected OpenVPN client",
    build=opnsense_use.address_use,
    key=opnsense_use.source_key,
)

FEEDS: dict[str, Feed] = {feed.provider: feed for feed in (CATO, APPGATE, FMC, PANORAMA, MERAKI, OPNSENSE)}


def _holders(snapshot: dict, panel: dict) -> list[dict]:
    """The node or site a panel names (none when it is not in the snapshot)."""
    if panel.get("node_id"):
        items, wanted = snapshot.get("nodes"), panel["node_id"]
    else:
        items, wanted = snapshot.get("sites"), panel.get("site_id")
    return [i for i in items or [] if isinstance(i, dict) and wanted and i.get("id") == wanted][:1]


async def store_address_use(feed: Feed, raw: dict, snapshot: dict, *, name: str = "") -> dict[str, Any] | None:
    """Replace the leases and scopes of the source's DHCP server with this
    collection's (``feed.build``), then store the scopes as DHCP pools.
    ``name``: the source's name (the snapshot's by default). ``None`` when
    nothing was collected to store (also when the builder found nothing to
    make a server for and there is none); else ``leases_stored`` and
    ``scopes_stored`` (``None``: not stored) and ``dhcp_server_id``."""
    found = feed.build(raw, snapshot)
    if found is None:
        return None
    result: dict[str, Any] = {"leases_stored": None, "scopes_stored": None, "dhcp_server_id": None}
    new_server = found.get("new_server", True)
    try:
        server = None
        base_url = feed.key(raw, snapshot)
        if base_url:
            source_name = name or str((snapshot.get("org") or {}).get("name") or "").strip()
            server = await collection_fed_server(
                provider=feed.provider,
                base_url=base_url,
                name=f"{source_name or feed.label + ' ' + feed.kind} ({feed.label})",
                notes=feed.notes,
                created_by=f"{feed.provider}-collection",
                create=new_server,
            )
        if server is None and not new_server:
            return None
        if server is None:
            text = f"Not stored: the collection names no {feed.kind}"
        elif not server.get("enabled"):
            text = f"Not stored: DHCP server '{server.get('name')}' is disabled in IPAM"
        else:
            scopes, leases = found["scopes"], found["leases"]
            if scopes is None:
                # The pools were not read: those stored before, counted again.
                scopes, leases = kept_scopes(await db.list_dhcp_scopes(server_id=int(server["id"])), leases)
            stored = await db.replace_dhcp_server_snapshot(
                int(server["id"]),
                scopes=scopes,
                leases=leases,
                sync_status="success",
                sync_message=f"{feed.label} collection: {len(leases)} addresses, {len(scopes)} ranges",
            )
            result.update(leases_stored=stored["leases"], scopes_stored=stored["scopes"], dhcp_server_id=server["id"])
            text = f"{stored['leases']} addresses and {stored['scopes']} ranges in DHCP server '{server.get('name')}'"
            await record_server_scopes(int(server["id"]))
    except Exception as exc:  # noqa: BLE001 - the snapshot is stored anyway
        LOGGER.warning("%s: addresses in use not stored: %s", feed.provider, type(exc).__name__)
        text = "Not stored: see the server log"
    for panel in found.get("panels") or []:
        for item in _holders(snapshot, panel):
            rows = [*panel.get("rows", []), ("IPAM DHCP server", text), ("Source", feed.source)]
            _add(item.setdefault("sections", []), kv_section(SECTION_ADDRESS_USE, rows))
    return result


async def after_collection(provider: str, raw: dict, snapshot: dict, org: dict) -> None:
    """Store what a collection of source ``org`` (its ``id`` and ``name``)
    found in use, when its provider has a feed. Never raises."""
    feed = FEEDS.get(provider)
    if feed is None:
        return
    try:
        await store_address_use(feed, raw, snapshot, name=str(org.get("name") or ""))
    except Exception as exc:  # noqa: BLE001 - the snapshot is stored anyway
        LOGGER.warning("%s: addresses in use of source %s not stored: %s", provider, org.get("id"), type(exc).__name__)
