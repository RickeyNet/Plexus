"""One vendor-neutral record of a site's WAN facts.

A vendor reader fills a ``SiteWan`` from what that vendor's last collection
stored (``netcontrol.integrations.meraki.wan_facts``); ``name_networks`` then
adds what Plexus can look up without asking the site or an outside service:
the network number (ASN) of each uplink's public address
(``netcontrol.flow_asn``, offline) and the ISP's name.

A fact nobody gave is ``None`` (or an empty list). It is never guessed and
never zero. ``netcontrol.outage_cause`` reads the record to say why a site
lost its connectivity.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from netcontrol.flow_asn import lookup_flow_asns


@dataclass
class WanSample:
    # The end of the period it was measured over.
    at: str
    loss_pct: float | None = None
    latency_ms: float | None = None


@dataclass
class PowerSignal:
    # What gave the signal: a UPS, a device's last message, and so on.
    device: str
    # "ok", "on_battery" or "lost".
    state: str
    at: str | None = None


@dataclass
class WanUplink:
    # Tells the site's devices apart; circuit records are matched to it.
    device: str
    name: str
    # "up", "degraded", "down" or "not_connected".
    state: str | None = None
    # The device's name for people; ``device`` is shown when there is none.
    device_name: str | None = None
    public_ip: str | None = None
    isp: str | None = None
    # Who named the ISP: "circuit" (a circuit record), "vendor" or "asn".
    isp_source: str | None = None
    asn: int | None = None
    loss_pct: float | None = None
    latency_ms: float | None = None
    # The end of the period the loss and latency were measured over.
    measured_at: str | None = None
    # The inventory host the device is, when known.
    host_id: int | None = None
    # Earlier loss and latency, in any order.
    samples: list[WanSample] = field(default_factory=list)
    # The device no longer reported, so the states are its last known ones.
    device_offline: bool = False


@dataclass
class WanTunnel:
    device: str
    peer: str
    # "up", "degraded" or "down".
    state: str | None = None
    third_party: bool = False
    # What the far end's own readings say of it: "up" or "down".
    peer_state: str | None = None


@dataclass
class RegionalOutage:
    """An ISP that is down in an area (``netcontrol.regional_outage``).
    Counts only: it goes to users who may not see the other sites."""

    # The ISP as this site's own link names it.
    isp: str
    affected: int
    # The affected sites and those that could have been: same ISP and area.
    comparable: int
    # How close to each other the sites went down.
    minutes: int
    # How far around the area reaches; ``None``: one city.
    radius_km: int | None = None
    # Whether sites of other ISPs in the area were compared, and did not drop.
    others_work: bool = False


@dataclass
class SiteWan:
    site_id: str
    name: str
    uplinks: list[WanUplink]
    tunnels: list[WanTunnel]
    address: str | None = None
    lat: float | None = None
    lng: float | None = None
    # When the collection the facts come from was made.
    observed_at: str | None = None
    # Whether a device that holds the site's uplinks still reported then.
    # When it did not, the uplink and tunnel states may be its last known ones.
    edge_online: bool | None = None
    power: list[PowerSignal] = field(default_factory=list)
    # How many other sites are down at the same time.
    other_sites_down: int | None = None
    regional: RegionalOutage | None = None


async def name_networks(uplinks: Collection[WanUplink], circuit_isp: Callable[[WanUplink], str | None]) -> None:
    """Fill in ``asn`` and ``isp`` of ``uplinks``, all with one lookup.

    ``circuit_isp`` gives the provider of the circuit record of an uplink. It
    wins over the vendor's name, which wins over the owner of the address in
    the ASN database."""
    found = await lookup_flow_asns([u.public_ip for u in uplinks if u.public_ip])
    for uplink in uplinks:
        record = found.get(uplink.public_ip or "")
        if record:
            uplink.asn = record["asn"]
        circuit = circuit_isp(uplink)
        if circuit:
            uplink.isp, uplink.isp_source = circuit, "circuit"
        elif not uplink.isp and record and record["asn_organization"]:
            uplink.isp, uplink.isp_source = record["asn_organization"], "asn"
