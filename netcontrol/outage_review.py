"""The cause of an outage, decided again once the site is back.

Some evidence only arrives afterwards: a device that restarted is seen at its
next poll. The availability tracker (``netcontrol.routes.topology_availability``)
calls ``review`` after each collection, for every source. For a site, device or WAN
uplink that came back within ``REVIEW_FOR`` it looks at the UPS on-battery and
device restart alerts of the inventory hosts of that site: the source's own
devices there, and whatever is placed at the same Geolocation site. When none
of the source's devices there is placed at a Geolocation site (it may have no
inventory host at all), the Geolocation site with the site's name is taken to
be it. With such evidence
the cause on its outage alert becomes ``power`` (``outage_cause.later_cause``),
keeping what was thought at the time.

Everything is read from the database, so a Plexus restart during or after the
outage changes nothing. It sends no notice and never raises.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

from netcontrol import alert_outage_cause, device_restart, inventory_sites
from netcontrol.integrations.apc.snmp import ALERT_ON_BATTERY
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.outage_cause import POWER_AFTER, POWER_BEFORE, later_cause
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.outage_review")

# How long after a site is back later reads still look for new evidence.
REVIEW_FOR = timedelta(hours=2)


def _object(text: str | None) -> dict:
    try:
        found = json.loads(text or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _takes_cause(provider: str, entity: dict, stored: str | None) -> bool:
    """Whether the outage of this entity has a cause to decide again: one
    that has one, a site, and the appliance of a vendor with no reader."""
    if stored or entity["entity_type"] == "site":
        return True
    return alert_outage_cause._reader(provider) is None and _object(entity.get("meta_json")).get("kind") == "appliance"


def _power_evidence(alerts: list[dict], lost_at: datetime, back_at: datetime) -> tuple[list[str], list[str], list[str]]:
    """The hosts that ran on battery during the outage, those first found on
    battery right after it, and those that restarted during it.

    A UPS at a dark site cannot be read, so its alert is often only raised by
    the first poll after the return."""
    on_battery: dict[str, None] = {}
    found_after: dict[str, None] = {}
    restarted: dict[str, None] = {}
    for alert in alerts:
        created, seen = parse_time(alert["created_at"]), parse_time(alert["last_seen_at"])
        if created is None or seen is None:
            continue
        if alert["metric"] == ALERT_ON_BATTERY:
            cleared = parse_time(alert["cleared_at"])
            if (
                created <= back_at + POWER_AFTER
                and seen >= lost_at - POWER_BEFORE
                and (cleared is None or cleared >= lost_at)
            ):
                (on_battery if created <= back_at else found_after)[str(alert["hostname"])] = None
        elif alert["value"] is not None:
            # The alert's value is the uptime its last reading found.
            booted = seen - timedelta(seconds=float(alert["value"]))
            # The loss is noticed some time after it happens.
            if lost_at - POWER_AFTER <= booted <= back_at:
                restarted[str(alert["hostname"])] = None
    return list(on_battery), [h for h in found_after if h not in on_battery], list(restarted)


async def _review(provider: str, org_ref: int, moment: datetime) -> int:
    entities = await db.list_came_back_entities(provider, org_ref, store_time(moment - REVIEW_FOR))
    by_key = {f"topo:{provider}:{org_ref}:{e['entity_type']}:{e['entity_id']}": e for e in entities}
    alerts = [
        a
        for a in await db.list_cleared_alerts(by_key, store_time(datetime.now(UTC) - REVIEW_FOR))
        if _takes_cause(provider, by_key[a["dedup_key"]], a["outage_cause"])
    ]
    if not alerts:
        return 0

    at_site: dict[str, set[int]] = defaultdict(set)
    sites = [by_key[a["dedup_key"]]["site"] for a in alerts]
    for row in await db.list_source_site_hosts(provider, org_ref, sites):
        at_site[row["site"]].add(int(row["host_id"]))
    hosts: dict[int, set[int]] = {}
    for alert in alerts:
        entity = by_key[alert["dedup_key"]]
        own = {int(h) for h in (alert["host_id"], entity["host_id"]) if h is not None}
        hosts[alert["id"]] = own | at_site.get(entity["site"], set())
    placed: dict[int, set[int]] = defaultdict(set)
    for row in await db.list_hosts_placed_with({h for found in hosts.values() for h in found}):
        placed[int(row["host_id"])].add(int(row["other_id"]))
    # A site that nothing places goes by its name.
    unplaced = {a["id"] for a in alerts if not any(h in placed for h in hosts[a["id"]])}
    names = {a["id"]: str(by_key[a["dedup_key"]]["site"] or "").strip().lower() for a in alerts if a["id"] in unplaced}
    named: dict[str, set[int]] = defaultdict(set)
    for row in await db.list_hosts_at_named_sites(names.values()):
        named[row["name"]].add(int(row["host_id"]))
    for alert_id, found in hosts.items():
        found.update(*[placed.get(h, set()) for h in found])
        found.update(named.get(names.get(alert_id, ""), set()))
    return await _decide(alerts, hosts)


async def _decide(alerts: list[dict], hosts: dict[int, set[int]], groups: dict[int, Any] | None = None) -> int:
    """Change the cause of each of these cleared alerts from the power and
    restart alerts of its ``hosts``. ``groups``: the inventory group of each
    host, for alerts that must not name a host outside their own host's."""
    lost = [t for a in alerts if (t := parse_time(a["created_at"])) is not None]
    if not lost:
        return 0
    evidence: dict[int, list[dict]] = defaultdict(list)
    for row in await db.list_host_power_alerts(
        {h for found in hosts.values() for h in found},
        (ALERT_ON_BATTERY, device_restart.METRIC),
        store_time(min(lost) - POWER_BEFORE),
    ):
        evidence[int(row["host_id"])].append(row)

    changed: dict[int, str] = {}
    for alert in alerts:
        lost_at, back_at = parse_time(alert["created_at"]), parse_time(alert["back_at"])
        if lost_at is None or back_at is None:
            continue
        rows = [row for host in sorted(hosts[alert["id"]]) for row in evidence.get(host, ())]
        if groups is not None:
            own_group = groups.get(int(alert["host_id"]))
            rows = [
                row if groups.get(int(row["host_id"])) == own_group else {**row, "hostname": "A device at the site"}
                for row in rows
            ]
        earlier = _object(alert["outage_cause"]) or None
        later = later_cause(earlier, *_power_evidence(rows, lost_at, back_at))
        if later is not None:
            answer = {**asdict(later), "thought_at_the_time": earlier}
            changed[int(alert["id"])] = json.dumps(answer)
    await db.set_cleared_alert_causes(changed)
    return len(changed)


async def review(provider: str, org_ref: int, *, now: str | None = None) -> int:
    """Decide again the causes of the outages of one source that ended not long
    before ``now``. Returns how many alerts changed."""
    try:
        return await _review(provider, int(org_ref), parse_time(now) or datetime.now(UTC))
    except Exception as exc:  # noqa: BLE001 - the alerts stay as they are
        LOGGER.warning("outage review: %s %s not reviewed: %s", provider, org_ref, type(exc).__name__)
        return 0


async def _review_hosts(moment: datetime) -> int:
    alerts = await db.list_cleared_host_down_alerts(store_time(moment - REVIEW_FOR))
    if not alerts:
        return 0
    sites = await inventory_sites.load([int(a["host_id"]) for a in alerts])
    site_of = {host_id: site for site in sites.values() for host_id in site.hosts}
    hosts = {a["id"]: set(site_of[int(a["host_id"])].hosts) for a in alerts if int(a["host_id"]) in site_of}
    groups = {host_id: site.hosts[host_id].group_id for host_id, site in site_of.items()}
    return await _decide([a for a in alerts if a["id"] in hosts], hosts, groups)


async def review_hosts(*, now: datetime | None = None) -> int:
    """As ``review``, for the host down alerts of inventory hosts. Returns how
    many alerts changed."""
    try:
        return await _review_hosts(now or datetime.now(UTC))
    except Exception as exc:  # noqa: BLE001 - the alerts stay as they are
        LOGGER.warning("outage review: hosts not reviewed: %s", type(exc).__name__)
        return 0
