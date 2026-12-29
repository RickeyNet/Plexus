"""Whether an ISP is down in a whole area, from the sites that use it.

``regional_outages`` compares every site Plexus knows a WAN link of
(``routes.db.site_wan_links``), whatever organization or vendor it comes
from, and answers per down entity with a ``wan_facts.RegionalOutage``: how
many of the comparable sites (same ISP, same area) lost that ISP's link
within ``WINDOW`` of each other. No database, no network, no vendor, and no
site's name: the answer goes into alerts of users who may not see the other
sites, so it holds counts and the alert's own ISP only.

A site lost an ISP's link when

- its devices still report and every link it has with that ISP is down; or
- the whole site is dark, and that ISP is the only one it had. A dark site
  with links of two ISPs says nothing about either.

A dark site is weaker evidence: the vendor's cloud, or Plexus, may have lost
contact instead. It counts only while its source is otherwise in contact: of
the source's sites elsewhere or on other ISPs, clearly fewer went dark in the
same window. A source with no such site to tell by is judged by its vendor's
other sources, and when they cannot tell either, its dark sites are left out.
The same comparison with the other ISPs' sites in the area keeps a local
power cut from being blamed on one ISP.

A site is left out of the comparison when its ISP, area or state is unknown,
when its source was not read for long, or when the link was down long before.
Whether a source is in contact is told only by what was read since the outage
began.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from netcontrol.floor_geometry import EARTH_RADIUS_M
from netcontrol.wan_facts import RegionalOutage

# Sites that went down this close to each other went down together. Not less:
# a source with no status reads is collected once an hour.
WINDOW = timedelta(hours=1)
# When a source was not read for longer than this, what it then finds down may
# have gone down at any time since: such a drop is not compared.
MAX_READ_GAP = timedelta(minutes=90)
RADIUS_KM = 50.0
MIN_SITES = 3
MIN_SHARE = 0.2
# The affected sites' share of the area must be this many times the share of
# the sites that went dark for reasons that cannot be this ISP.
CONTRAST = 3
# Sites this close to each other (degrees) are compared around one point, so
# that thousands of sites in one city are not each compared with all others.
_CELL = 0.1

# Words an ISP's name may end with that do not tell it from another one.
_ENDINGS = frozenset(
    "inc incorporated llc ltd limited corp corporation company co gmbh plc sa ag bv cable communications "
    "enterprise enterprises business internet service services telecom telecommunications network networks".split()
)
_NO_ISP = {"", "unknown", "none", "n a", "na", "private", "other"}

# (provider, org_ref, entity_type, entity_id)
Ident = tuple[str, int, str, str]
Source = tuple[str, int]
Position = tuple[float, float]


@dataclass
class SiteLink:
    """One WAN link of a site, with the tracked state of it and its device."""

    provider: str
    org_ref: int
    site_id: str
    entity_id: str
    device_id: str
    name: str
    isp: str = ""
    # "circuit", "vendor" or "asn", as ``WanUplink.isp_source``.
    isp_source: str = ""
    asn: int | None = None
    lat: float | None = None
    lng: float | None = None
    # City, state and country, for a site with no position.
    place: str = ""
    # The country code a vendor gives, for ``netcontrol.outage_sources``.
    country: str = ""
    # "up", "degraded", "down", "unknown", or "" for a link not reported now.
    state: str = ""
    down_since: datetime | None = None
    device_state: str = ""
    device_down_since: datetime | None = None
    # When the source was last read, and the last read that came after a gap.
    read_at: datetime | None = None
    gap_at: datetime | None = None

    @property
    def source(self) -> Source:
        return self.provider, self.org_ref


def isp_name(name: str) -> str:
    """An ISP's name without what differs between a vendor, a circuit record
    and the ASN database ("Example Cable, Inc." is "example")."""
    words = re.sub(r"[^\w]+", " ", str(name or "").lower()).split()
    if " ".join(words) in _NO_ISP:
        return ""
    while len(words) > 1 and words[-1] in _ENDINGS:
        words.pop()
    return " ".join(words)


def isp_search_name(name: str) -> str:
    """``name`` as written, without the endings :func:`isp_name` drops: what to
    search an outside list for. "" for an ISP that is unknown."""
    if not isp_name(name):
        return ""
    words = str(name).split()
    while len(words) > 1 and re.sub(r"[^\w]+", "", words[-1].lower()) in _ENDINGS | {""}:
        words.pop()
    return " ".join(words).rstrip(",")


def isp_keys(links: Collection[SiteLink]) -> dict[int, str]:
    """The ISP of each link (by ``id``), one key for all links of an ISP;
    a link whose ISP is unknown is left out.

    A link is its network number and its name, and links that share either are
    of one ISP. The name on a circuit record does not join network numbers:
    a reseller's circuits run over several ISPs, and the network is what
    fails. When all its circuits with a known number are on one network, a
    link with that name and no number is taken to be on it too."""
    parent: dict[str, str] = {}

    def root(key: str) -> str:
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    keys: dict[int, str] = {}
    networks: dict[str, set[str]] = defaultdict(set)
    for link in links:
        name = isp_name(link.isp)
        number = f"as:{link.asn}" if link.asn else ""
        if number and name and link.isp_source != "circuit":
            parent[root(f"name:{name}")] = root(number)
        elif number and name:
            networks[f"name:{name}"].add(number)
        if number or name:
            keys[id(link)] = number or f"name:{name}"
    for name, numbers in networks.items():
        found = {root(number) for number in numbers}
        # Not a name that is an ISP's own already.
        if len(found) == 1 and root(name).startswith("name:"):
            parent[root(name)] = found.pop()
    return {link: root(key) for link, key in keys.items()}


def _distance_km(a: Position, b: Position) -> float:
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    half_lat, half_lng = (lat2 - lat1) / 2, math.radians(b[1] - a[1]) / 2
    h = math.sin(half_lat) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(half_lng) ** 2
    return 2 * EARTH_RADIUS_M / 1000 * math.asin(min(1.0, math.sqrt(h)))


@dataclass
class _Isp:
    """What a site says about one ISP."""

    up: bool
    since: datetime | None
    # The entities that are down with it, and the name its own links give it.
    idents: list[Ident]
    name: str


@dataclass
class _Site:
    source: Source
    read_at: datetime | None
    # "live" (a device reports), "dark" or "unknown".
    contact: str = "unknown"
    dark_since: datetime | None = None
    # Every ISP the site has a link of, whether it can be compared or not.
    has: set[str] = field(default_factory=set)
    # The ISPs it can be compared for.
    isps: dict[str, _Isp] = field(default_factory=dict)
    position: Position | None = None
    place: str = ""


def _certain(since: datetime | None, gap_at: datetime | None) -> bool:
    return since is not None and since != gap_at


def _site(links: list[SiteLink], keys: Mapping[int, str]) -> _Site:
    first = links[0]
    site = _Site(first.source, first.read_at)
    site.has = {keys[id(link)] for link in links if id(link) in keys}
    placed = next((link for link in links if link.lat is not None and link.lng is not None), None)
    if placed is not None and placed.lat is not None and placed.lng is not None:
        site.position = (placed.lat, placed.lng)
    site.place = next((link.place for link in links if link.place), "")

    def label(key: str) -> str:
        own = [link for link in links if keys.get(id(link)) == key]
        return next((link.isp for link in own if link.isp), f"AS{own[0].asn}")

    live = {link.device_id for link in links if link.device_state in ("up", "degraded")}
    if live:
        site.contact = "live"
        for key in site.has:
            mine = [link for link in links if link.device_id in live and keys.get(id(link)) == key]
            if any(link.state in ("up", "degraded") for link in mine):
                site.isps[key] = _Isp(True, None, [], label(key))
                continue
            since = [link.down_since for link in mine if link.down_since is not None]
            if not mine or len(since) < len(mine) or any(link.state != "down" for link in mine):
                continue
            # The same link working on the other device of a pair: the device
            # lost it, the ISP did not.
            names = {link.name for link in mine}
            if any(link.name in names and link.device_id in live and link.state == "up" for link in links):
                continue
            if _certain(max(since), first.gap_at):
                idents = [(*link.source, "uplink", link.entity_id) for link in mine]
                site.isps[key] = _Isp(False, max(since), idents, label(key))
        return site

    devices = {link.device_id: link for link in links}
    went = [link.device_down_since for link in devices.values() if link.device_down_since is not None]
    if len(went) < len(devices) or any(link.device_state != "down" for link in devices.values()):
        return site
    site.contact, site.dark_since = "dark", max(went)
    # A link that was dead long before did not take the site down.
    in_use = [
        link
        for link in links
        if not (link.state == "down" and link.down_since and link.down_since < site.dark_since - WINDOW)
    ]
    used = {keys.get(id(link)) for link in in_use}
    only = used.pop() if len(used) == 1 else None
    if only is not None and _certain(site.dark_since, first.gap_at):
        idents = [(*first.source, "device", device) for device in devices]
        idents.append((*first.source, "site", first.site_id))
        idents += [(*link.source, "uplink", link.entity_id) for link in in_use if link.state == "down"]
        site.isps[only] = _Isp(False, site.dark_since, idents, label(only))
    return site


class _Areas:
    """The sites by area: around a position, or in one named place."""

    def __init__(self, sites: list[_Site]) -> None:
        self._squares: dict[tuple[int, int], list[_Site]] = defaultdict(list)
        self._places: dict[str, list[_Site]] = defaultdict(list)
        self._found: dict[object, list[_Site]] = {}
        for site in sites:
            if site.position:
                self._squares[self._square(*site.position)].append(site)
            elif site.place:
                self._places[site.place].append(site)

    @staticmethod
    def _square(lat: float, lng: float) -> tuple[int, int]:
        return math.floor(lat), math.floor(lng) % 360

    @staticmethod
    def key(site: _Site) -> object | None:
        """The area of ``site``; ``None`` when it is unknown."""
        if site.position:
            return round(site.position[0] / _CELL), round(site.position[1] / _CELL)
        return site.place or None

    def around(self, key: object) -> list[_Site]:
        if key not in self._found:
            self._found[key] = self._near(key) if isinstance(key, tuple) else self._places[str(key)]
        return self._found[key]

    def _near(self, cell: tuple) -> list[_Site]:
        center = (cell[0] * _CELL, cell[1] * _CELL)
        km_a_degree = 111.0 * max(0.05, math.cos(math.radians(center[0])))
        reach = math.ceil(RADIUS_KM / km_a_degree)
        lat, lng = self._square(*center)
        columns = {(lng + step) % 360 for step in range(-reach, reach + 1)}
        return [
            site
            for row in range(lat - 1, lat + 2)
            for column in columns
            for site in self._squares.get((row, column), ())
            if site.position and _distance_km(center, site.position) <= RADIUS_KM
        ]


@dataclass
class _Dark:
    """Of some sites, how many went dark in the window and how many report."""

    dark: int = 0
    live: int = 0

    def __sub__(self, other: _Dark) -> _Dark:
        return _Dark(self.dark - other.dark, self.live - other.live)

    @property
    def share(self) -> float | None:
        total = self.dark + self.live
        return self.dark / total if total else None


class _Window:
    """How each source's sites did between two times."""

    def __init__(self, sites: list[_Site], start: datetime, end: datetime) -> None:
        self.start, self.end = start, end
        self._all: dict[Source, _Dark] = defaultdict(_Dark)
        self._on: dict[tuple[Source, str], _Dark] = defaultdict(_Dark)
        for site in sites:
            for count in (self._all[site.source], *(self._on[site.source, key] for key in site.has)):
                self.add(count, site)

    def add(self, count: _Dark, site: _Site) -> None:
        if site.contact == "live" and site.read_at is not None and site.read_at >= self.start:
            count.live += 1
        elif site.dark_since is not None and self.start <= site.dark_since <= self.end:
            count.dark += 1

    def in_contact(self, source: Source, isp: str, here: _Dark, share: float) -> bool:
        """Whether the dark sites of ``source`` can be the ISP's doing.
        ``here``: its sites on that ISP in the area. ``share``: how much of
        the area is affected."""
        on_isp = self._on[source, isp]
        for others in (self._all[source] - on_isp, on_isp - here):
            if others.share is not None:
                return others.share * CONTRAST <= share
        if here.live:
            return True
        vendor = _Dark()
        for other, count in self._all.items():
            if other[0] == source[0] and other != source:
                vendor.dark += count.dark
                vendor.live += count.live
        return vendor.share is not None and vendor.share * CONTRAST <= share


def _together(times: list[datetime], at: datetime) -> tuple[datetime, datetime]:
    """The span of at most ``WINDOW`` around ``at`` that holds the most of
    ``times`` (sorted), the earliest of equals."""
    near = [t for t in times if at - WINDOW <= t <= at + WINDOW]
    counts = Counter(near)
    best, best_count = at, 0
    starts = sorted(t for t in counts if t <= at)
    for start in starts:
        count = sum(n for t, n in counts.items() if start <= t <= start + WINDOW)
        if count > best_count:
            best, best_count = start, count
    return best, best + WINDOW


def _judge(
    isp: str,
    near: list[_Site],
    at: datetime,
    windows: dict[tuple[datetime, datetime], _Window],
    sites: list[_Site],
) -> tuple[RegionalOutage, set[Source]] | None:
    """The outage of ``isp`` around ``at`` among the sites ``near`` each
    other (its ``isp`` name is filled in per site), and the sources whose
    dark sites are left out of it."""
    known = [(site, site.isps[isp]) for site in near if isp in site.isps]
    times = sorted(view.since for _, view in known if view.since is not None)
    if len(times) < MIN_SITES:
        return None
    start, end = _together(times, at)
    window = windows.get((start, end))
    if window is None:
        window = windows[start, end] = _Window(sites, start, end)

    affected: list[_Site] = []
    spared: list[_Site] = []
    for site, view in known:
        if view.since is not None and start <= view.since <= end:
            affected.append(site)
        elif (view.up and site.read_at is not None and site.read_at >= start - MAX_READ_GAP) or (
            view.since and view.since > end
        ):
            spared.append(site)
    if len(affected) < MIN_SITES:
        return None
    share = len(affected) / (len(affected) + len(spared))

    here: dict[Source, _Dark] = defaultdict(_Dark)
    for site in near:
        if isp in site.has:
            window.add(here[site.source], site)
    lost_contact = {
        source
        for source in {site.source for site in affected if site.contact == "dark"}
        if not window.in_contact(source, isp, here[source], share)
    }
    affected = [s for s in affected if s.contact == "live" or s.source not in lost_contact]
    spared = [s for s in spared if s.source not in lost_contact]
    if len(affected) < MIN_SITES:
        return None
    share = len(affected) / (len(affected) + len(spared))
    if share < MIN_SHARE:
        return None

    neighbours = _Dark()
    for site in near:
        # A site whose ISP is unknown may well be on this one.
        if site.has and isp not in site.has and site.source not in lost_contact:
            window.add(neighbours, site)
    if neighbours.share is not None and neighbours.share * CONTRAST > share:
        return None
    outage = RegionalOutage(
        isp="",
        affected=len(affected),
        comparable=len(affected) + len(spared),
        minutes=int(WINDOW.total_seconds() // 60),
        radius_km=None if near[0].position is None else int(RADIUS_KM),
        others_work=neighbours.share is not None,
    )
    return outage, lost_contact


def regional_outages(
    links: Collection[SiteLink], *, since: datetime | None, idents: Collection[Ident] = ()
) -> dict[Ident, RegionalOutage]:
    """The regional outage each down entity is part of: a link, or the
    devices and the site entity of a dark site.

    Looks at the sites that went down at ``since`` or later (``None``:
    none) and at those of ``idents``. An entity with no regional outage is
    not in the answer."""
    keys = isp_keys(links)
    by_site: dict[tuple[str, int, str], list[SiteLink]] = defaultdict(list)
    for link in links:
        by_site[link.provider, link.org_ref, link.site_id].append(link)
    sites = [_site(found, keys) for found in by_site.values()]
    areas = _Areas(sites)
    wanted = set(idents)
    windows: dict[tuple[datetime, datetime], _Window] = {}
    judged: dict[tuple, tuple[RegionalOutage, set[Source]] | None] = {}
    out: dict[Ident, RegionalOutage] = {}
    for site in sites:
        area = areas.key(site)
        if area is None:
            continue
        for isp, view in site.isps.items():
            if view.since is None:
                continue
            if not ((since is not None and view.since >= since) or wanted.intersection(view.idents)):
                continue
            key = (isp, area, view.since)
            if key not in judged:
                judged[key] = _judge(isp, areas.around(area), view.since, windows, sites)
            found = judged[key]
            if found is None or (site.contact == "dark" and site.source in found[1]):
                continue
            out.update(dict.fromkeys(view.idents, replace(found[0], isp=view.name)))
    return out
