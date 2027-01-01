"""The likely outage cause an availability alert carries.

``causes`` is asked by the availability tracker
(``netcontrol.routes.topology_availability``) about the entities whose down
alert it is about to raise. A provider takes part by having a reader of its
stored snapshot in ``_reader``; the rules that pick the cause
(``netcontrol.outage_cause``) are the same for every provider.

A site's cause goes to the alert that stands for it. A vendor that tracks
sites (Cato) has a site entity; a Meraki site has none: when it goes dark, the
alert is that of its appliance, and the uplinks are held behind it. An
OPNsense firewall has no site entity either: its gateways alert as uplinks. So the
down alert of an appliance gets the site's cause, unless another appliance of
the site still works (a standby pair: the site is not down). Other devices get
none.

An entity that is part of a regional ISP outage (``netcontrol.site_wan_links``)
gets that cause for every provider, also one with no reader.

The UPS on-battery alerts of the inventory hosts at a site
(``netcontrol.site_power``) are its power signals, whatever the provider.

It only adds to an alert: it never raises, and it gives up after
``BUDGET_SECONDS`` so that alerts are not held up. An entity it could not
decide in time, or at all, is left out and alerts as it would without it.
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol import site_power
from netcontrol.integrations.apc.snmp import ALERT_ON_BATTERY
from netcontrol.integrations.availability import node_state
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.outage_cause import POWER_BEFORE, likely_cause, regional_cause
from netcontrol.telemetry import configure_logging
from netcontrol.wan_facts import RegionalOutage, SiteWan

LOGGER = configure_logging("plexus.alert_outage_cause")

ENTITY_TYPES = ("site", "uplink", "device")
# For all the causes of one collection together.
BUDGET_SECONDS = 5.0

Reader = Callable[[int, dict, Collection[str]], Awaitable[dict[str, SiteWan]]]


def _reader(provider: str) -> Reader | None:
    """What reads the WAN records of sites from a snapshot of ``provider``."""
    if provider == "meraki":
        from netcontrol.integrations.meraki.wan_facts import read_sites_wan_facts

        return read_sites_wan_facts
    if provider == "cato":
        from netcontrol.integrations.cato.wan_facts import read_sites_wan_facts as read_cato

        return read_cato
    if provider == "cisco_sdwan":
        from netcontrol.integrations.cisco_sdwan.wan_facts import read_sites_wan_facts as read_sdwan

        return read_sdwan
    if provider == "opnsense":
        from netcontrol.integrations.opnsense.wan_facts import read_sites_wan_facts as read_opnsense

        return read_opnsense
    return None


def has_reader(provider: str) -> bool:
    """Whether an outage cause is read from the snapshots of ``provider``."""
    return _reader(provider) is not None


class _Snapshot:
    """The parts of a snapshot that tell which site an entity stands for."""

    def __init__(self, snapshot: dict) -> None:
        self.nodes = {str(n.get("id")): n for n in snapshot.get("nodes") or []}
        # The sites with an appliance that works.
        self.served = {
            n.get("site")
            for n in self.nodes.values()
            if n.get("kind") == "appliance" and node_state(n.get("status")) in ("up", "degraded")
        }

    def site_id(self, t: dict) -> str | None:
        """The site whose cause the down alert of ``t`` takes, if any."""
        if t["entity_type"] == "site":
            return str(t["entity_id"])
        # An uplink's id is "uplink:<wan node>>d:<serial>:<port>", a device's "d:<serial>".
        entity_id = str(t["entity_id"])
        if t["entity_type"] == "uplink":
            found = re.search(r">(d:[^:#]+)", entity_id)
            entity_id = found[1] if found else ""
        node = self.nodes.get(entity_id)
        if not node or not node.get("site"):
            return None
        if t["entity_type"] == "device":
            # A snapshot that does not show it down is older than the outage.
            if node.get("kind") != "appliance" or node_state(node.get("status")) != "down":
                return None
            if node["site"] in self.served:
                return None
        return str(node["site"])


async def _read_facts(
    down: list[dict], snapshot: dict
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, int, str], SiteWan]]:
    """The site each of ``down`` stands for, by entity, and the WAN records of
    those sites, each source's read at once."""
    view = _Snapshot(snapshot)
    site_of: dict[tuple[str, str], str] = {}
    wanted: dict[tuple[str, int], set[str]] = defaultdict(set)
    for t in down:
        if _reader(str(t.get("provider") or "")) and (site_id := view.site_id(t)):
            site_of[t["entity_type"], t["entity_id"]] = site_id
            wanted[str(t["provider"]), int(t["org_ref"])].add(site_id)
    facts: dict[tuple[str, int, str], SiteWan] = {}
    for (provider, org_ref), site_ids in wanted.items():
        reader = _reader(provider)
        if reader is not None:
            read = await reader(org_ref, snapshot, site_ids)
            facts.update({(provider, org_ref, site_id): site for site_id, site in read.items()})
    return site_of, facts


async def _read_power(
    down: list[dict], idents: Collection[tuple[str, str]], since: datetime
) -> dict[tuple[str, str], tuple[list[dict], Any]]:
    """For each entity of ``idents``: the UPS on-battery alerts, open or seen
    since ``since``, of the hosts at its site, and the inventory group of its
    own host (``None`` without one)."""
    sources: dict[tuple[str, int], dict[tuple[str, str], tuple[str, set[int]]]] = defaultdict(dict)
    for t in down:
        ident = (t["entity_type"], t["entity_id"])
        if ident in idents:
            own = {int(t["host_id"])} if t.get("host_id") else set()
            sources[str(t["provider"]), int(t["org_ref"])][ident] = (str(t.get("site") or ""), own)
    hosts: dict[tuple[str, str], set[int]] = {}
    own_host: dict[tuple[str, str], int] = {}
    for (provider, org_ref), sites in sources.items():
        hosts.update(await site_power.hosts_at_source_sites(provider, org_ref, sites))
        own_host.update({ident: min(own) for ident, (_, own) in sites.items() if own})
    alerts = await db.list_host_power_alerts(
        {h for found in hosts.values() for h in found}, (ALERT_ON_BATTERY,), store_time(since)
    )
    groups = await site_power.groups_of(own_host.values()) if alerts else {}
    by_host: dict[int, list[dict]] = defaultdict(list)
    for alert in alerts:
        by_host[int(alert["host_id"])].append(alert)
    return {
        ident: (
            [a for h in sorted(found) for a in by_host.get(h, ())],
            groups.get(own_host.get(ident, 0)),
        )
        for ident, found in hosts.items()
    }


async def causes(
    transitions: list[dict],
    snapshot: dict,
    *,
    now: str | None = None,
    lost_now: bool = True,
    regional: Mapping[tuple[str, int, str, str], RegionalOutage] | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    """``{(entity_type, entity_id): {"cause", "confidence", "evidence",
    "regional"}}`` of the sites, uplinks and Meraki appliances among
    ``transitions`` that are down, and of anything in ``regional`` (the
    regional outage an entity is part of, ``site_wan_links.outages``).

    ``lost_now``: ``snapshot`` is the reading that found them down, so its
    time is when the connection was lost; otherwise that time is not known.
    A snapshot with ``lost_at`` is a last reading of a source that could not be
    connected to since then (``routes.opnsense_reach``): its ``lost_note`` is
    added to the evidence of the device.
    A transition with ``was_behind`` went down earlier, so it is not either."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    down = [
        t
        for t in transitions
        if t.get("entity_type") in ENTITY_TYPES and (t.get("new_state") or t.get("state")) == "down"
    ]
    if not down:
        return found
    site_of: dict[tuple[str, str], str] = {}
    facts: dict[tuple[str, int, str], SiteWan] = {}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BUDGET_SECONDS
    try:
        site_of, facts = await asyncio.wait_for(_read_facts(down, snapshot), BUDGET_SECONDS)
    except Exception as exc:  # noqa: BLE001 - a cause must never cost an alert
        LOGGER.warning("outage cause: sites not read: %s", type(exc).__name__)
    at = parse_time(now) or datetime.now(UTC)
    power: dict[tuple[str, str], tuple[list[dict], Any]] = {}
    if site_of:
        read_times = [when for site in facts.values() if (when := parse_time(site.observed_at))]
        try:
            power = await asyncio.wait_for(
                _read_power(down, site_of.keys(), min([at, *read_times]) - POWER_BEFORE),
                max(0.0, deadline - loop.time()),
            )
        except Exception as exc:  # noqa: BLE001 - the cause is decided without it
            LOGGER.warning("outage cause: UPS alerts not read: %s", type(exc).__name__)
    for t in down:
        ident = (t["entity_type"], t["entity_id"])
        try:
            source = (str(t["provider"]), int(t["org_ref"]))
            outage = (regional or {}).get((*source, str(t["entity_type"]), str(t["entity_id"])))
            site = facts.get((*source, site_of.get(ident, "")))
            if site is not None:
                lost_at = None
                if lost_now and "was_behind" not in t:
                    lost_at = parse_time(snapshot.get("lost_at")) or parse_time(site.observed_at)
                alerts, group_id = power.get(ident, ([], None))
                signals = site_power.signals(alerts, lost_at, group_id)
                site = replace(site, regional=outage, power=[*site.power, *signals])
                found[ident] = asdict(likely_cause(site, now=at, lost_at=lost_at))
                if t["entity_type"] == "device" and (note := snapshot.get("lost_note")):
                    found[ident]["evidence"] = [*found[ident]["evidence"], note]
            elif outage is not None:
                found[ident] = asdict(regional_cause(outage))
        except Exception as exc:  # noqa: BLE001 - a cause must never cost an alert
            LOGGER.warning("outage cause: %s not decided: %s", t.get("entity_id"), type(exc).__name__)
    return found
