"""The sites inventory hosts make up, for the cause of their outages.

A site is a Geolocation site; which hosts are at it (their Site, rack, floor
plan pin or circuit records) and which circuits end there is read from the
database (``routes.db.inventory_sites``). Nothing is polled for it. A site is
**dark** when a polled host there is down and none answers, nor has an
integration read one as up since. A down host that never answered a poll still
kept (one dead for longer than polls are kept) says nothing about when, as long
as another down host there did.

``links`` gives these sites to the regional comparison
(``netcontrol.regional_outage``) beside those of the integrations. A site
where an integration reports WAN links is left to the integration, so that
one building is not counted twice.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import routes.database as db

from netcontrol.floor_geometry import valid_latlng
from netcontrol.integrations.traffic import parse_time
from netcontrol.managed_targets import address_confirmed
from netcontrol.regional_outage import MAX_READ_GAP, WINDOW, Ident, SiteLink, isp_name

PROVIDER = "inventory"


@dataclass
class Host:
    id: int
    hostname: str
    group_id: int | None
    # "up", "down", or "" when it is not polled or never answered either way.
    state: str
    since: datetime | None
    # Whether a poll that worked before it went down is still kept.
    answered: bool
    # Whether it answered shortly before it went down: else when it did is
    # not known (Plexus was off, or it never answered).
    certain: bool
    seen_up_at: datetime | None


@dataclass
class Site:
    id: int
    name: str
    address: str
    position: tuple[float, float] | None
    hosts: dict[int, Host] = field(default_factory=dict)
    # The provider of each active circuit that ends here, by circuit id.
    circuits: dict[int, str] = field(default_factory=dict)
    # The integration devices that report this site's WAN links.
    covered: set[Ident] = field(default_factory=set)

    def counted(self) -> list[Host]:
        """The hosts that tell how the site is: those up or down, without the
        down ones that never answered when another down one did."""
        known = [h for h in self.hosts.values() if h.state]
        if any(h.state == "down" and h.answered for h in known):
            return [h for h in known if h.state == "up" or h.answered]
        return known

    def lost_at(self) -> datetime | None:
        """When the site went dark; ``None`` when it is not dark."""
        hosts = self.counted()
        since = [h.since for h in hosts if h.state == "down" and h.since is not None]
        if not since or any(h.state == "up" for h in hosts):
            return None
        last = max(since)
        if any(h.seen_up_at is not None and h.seen_up_at > last for h in self.hosts.values()):
            return None
        return last

    def certain(self) -> bool:
        """Whether when the site went dark is known: judged by the hosts lost
        then, not by one that was down long before."""
        lost_at = self.lost_at()
        return lost_at is not None and any(
            h.certain
            for h in self.counted()
            if h.state == "down" and h.since is not None and lost_at - h.since <= WINDOW
        )


def _state(row: dict) -> str:
    if not row["polled"] or not address_confirmed(row):
        return ""
    return row["state"] if row["state"] in ("up", "down") else ""


async def load(host_ids: tuple[int, ...] | list[int] = ()) -> dict[int, Site]:
    """Every site with an active circuit, and the sites of ``host_ids``, by
    id. A site with no host is left out."""
    ends = await db.list_circuit_ends()
    if not ends and not host_ids:
        return {}
    sites: dict[int, Site] = {}
    for row in await db.list_site_members(host_ids):
        site = sites.get(int(row["site_id"]))
        if site is None:
            position = valid_latlng(row["lat"], row["lng"])
            site = sites[int(row["site_id"])] = Site(
                int(row["site_id"]), str(row["site_name"]), str(row["address"] or ""), position
            )
        since, last_ok = parse_time(row["since"]), parse_time(row["last_ok"])
        site.hosts[int(row["host_id"])] = Host(
            id=int(row["host_id"]),
            hostname=str(row["hostname"]),
            group_id=row["group_id"],
            state=_state(row),
            since=since,
            answered=last_ok is not None,
            certain=since is not None and last_ok is not None and since - last_ok <= MAX_READ_GAP,
            seen_up_at=parse_time(row["seen_up_at"]),
        )
    for end in ends:
        if (site := sites.get(int(end["site_id"]))) is not None:
            site.circuits[int(end["circuit_id"])] = str(end["provider"])
    for row in await db.list_covered_sites(sites):
        sites[int(row["site_id"])].covered.add((str(row["provider"]), int(row["org_ref"]), "device", row["device_id"]))
    return sites


def links(sites: dict[int, Site], moment: datetime) -> list[SiteLink]:
    """The circuits of these sites as WAN links of their hosts."""
    out: list[SiteLink] = []
    for site in sites.values():
        if not site.circuits or site.covered:
            continue
        hosts = site.counted()
        lost_at = site.lost_at()
        # All down, but something else says the site works: it tells nothing.
        if lost_at is None and not any(h.state == "up" for h in hosts):
            continue
        # A host that answers only speaks for the ISP when there is one.
        one_isp = len({isp_name(p) for p in site.circuits.values()}) == 1
        gap_at = None if site.certain() else lost_at
        for host in hosts:
            for circuit_id, provider in site.circuits.items():
                out.append(
                    SiteLink(
                        provider=PROVIDER,
                        org_ref=0,
                        site_id=str(site.id),
                        entity_id=f"circuit:{circuit_id}:{host.id}",
                        device_id=str(host.id),
                        name=f"circuit:{circuit_id}",
                        isp=provider,
                        isp_source="circuit",
                        lat=site.position[0] if site.position else None,
                        lng=site.position[1] if site.position else None,
                        state="up" if host.state == "up" and one_isp else "",
                        device_state=host.state,
                        device_down_since=host.since if host.state == "down" else None,
                        read_at=moment,
                        gap_at=gap_at,
                    )
                )
    return out
