"""One vendor-neutral record of a site's WAN facts.

A vendor reader fills a ``SiteWan`` from what that vendor's last collection
stored (``netcontrol.integrations.meraki.wan_facts``); ``name_networks`` then
adds what Plexus can look up without asking the site or an outside service:
the loss and latency stored for each uplink (``add_stored_samples``), the
network number (ASN) of each uplink's public address
(``netcontrol.flow_asn``, offline) and the ISP's name.

A fact nobody gave is ``None`` (or an empty list). It is never guessed and
never zero. ``netcontrol.outage_cause`` reads the record to say why a site
lost its connectivity.
"""

from __future__ import annotations

import asyncio
from bisect import bisect_right
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import timedelta

import routes.database as db

from netcontrol.flow_asn import lookup_flow_asns
from netcontrol.integrations.availability import edge_entity_id
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.wan_facts")

# How far back the earlier loss and latency of an uplink go.
SAMPLE_HISTORY = timedelta(hours=24)
# For reading it. Well under the time all the causes of a collection share
# (``alert_outage_cause.BUDGET_SECONDS``): a slow read costs the history only.
SAMPLE_READ_SECONDS = 2.0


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


async def add_stored_samples(
    provider: str,
    org_ref: int,
    snapshot: dict,
    sites: Collection[SiteWan],
    device_of: Callable[[str], str] = str,
    bucket: timedelta = timedelta(0),
) -> None:
    """Add the loss and latency stored for each uplink of ``sites`` over the
    ``SAMPLE_HISTORY`` up to ``snapshot`` to its ``samples``, all with one
    read. A time the snapshot already has a sample of is left as it is.

    ``bucket`` is the length of the period a sample was measured over, for a
    vendor whose buckets of two collections need not line up: a stored one that
    overlaps a measured one of the snapshot is the same loss read again, and is
    left out.

    ``device_of`` turns the node id of a device into ``WanUplink.device``.
    Never raises: without the history, also when it is not read within
    ``SAMPLE_READ_SECONDS``, an uplink keeps what the snapshot had."""
    until = parse_time(snapshot.get("generated_at"))
    if until is None:
        return
    uplinks = {(u.device, u.name): u for site in sites for u in site.uplinks}
    # By the id availability tracking stores a link's samples under.
    links: dict[str, WanUplink] = {}
    for edge in snapshot.get("edges") or []:
        if edge.get("kind") == "uplink":
            key = (device_of(str(edge.get("b"))), str(edge.get("b_port") or edge.get("a")))
            if key in uplinks:
                links[edge_entity_id(provider, edge)] = uplinks[key]
    try:
        stored = await asyncio.wait_for(
            db.list_topology_entity_quality_samples(
                provider,
                org_ref,
                "uplink",
                links,
                since=store_time(until - SAMPLE_HISTORY),
                until=store_time(until),
            ),
            SAMPLE_READ_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - the cause is decided without it
        LOGGER.warning("wan facts: %s org %s history not read: %s", provider, org_ref, type(exc).__name__)
        return
    for entity_id, rows in stored.items():
        uplink = links[entity_id]
        have = {parse_time(s.at) for s in uplink.samples}
        # When the measured buckets of the snapshot end.
        ends = sorted(
            at
            for s in uplink.samples
            if (s.loss_pct is not None or s.latency_ms is not None) and (at := parse_time(s.at))
        )
        for row in rows:
            at = parse_time(row["sampled_at"])
            if at in have:
                continue
            if at is not None:
                # The first snapshot bucket that ends after this one starts.
                first = bisect_right(ends, at - bucket)
                if first < len(ends) and ends[first] < at + bucket:
                    continue
            uplink.samples.append(
                WanSample(at=row["sampled_at"], loss_pct=row["loss_pct"], latency_ms=row["latency_ms"])
            )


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
