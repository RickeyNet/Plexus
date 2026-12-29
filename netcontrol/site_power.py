"""What the inventory hosts at a site say about its power, for the cause of an
outage.

``netcontrol.host_outage_cause`` (inventory hosts) and
``netcontrol.alert_outage_cause`` (integration sources) read the UPS
on-battery alerts of a site as ``signals`` when a down alert is raised;
``netcontrol.outage_review`` decides it again once the site is back.

The text of an alert is read by those who may see its host's group, so it
names no host outside that group (``shown_name``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any

import routes.database as db

from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.outage_cause import POWER_AFTER
from netcontrol.wan_facts import PowerSignal


def shown_name(row: dict, group_id: Any, otherwise: str) -> str:
    """The host name of an alert ``row``, on an alert whose own host is in
    inventory group ``group_id`` (``None``: it has no inventory host, so who
    reads it is not limited to a group); ``otherwise`` for a host those
    readers may not see."""
    return str(row["hostname"]) if group_id is not None and row["group_id"] == group_id else otherwise


async def groups_of(host_ids: Collection[int]) -> dict[int, Any]:
    """The inventory group of each of these hosts."""
    ids = sorted(set(host_ids))
    return {int(h["id"]): h["group_id"] for h in await db.get_hosts_by_ids(ids)} if ids else {}


def signals(alerts: list[dict], lost_at: datetime | None, group_id: Any) -> list[PowerSignal]:
    """The UPS on-battery ``alerts`` that were not over when the connection
    was lost, timed by the last reading up to then. When that time is not
    known (``lost_at`` ``None``), only those still open, by their last
    reading. ``netcontrol.outage_cause`` decides which are too old."""
    out = []
    for alert in alerts:
        created, seen = parse_time(alert["created_at"]), parse_time(alert["last_seen_at"])
        cleared = parse_time(alert["cleared_at"])
        if created is None or seen is None:
            continue
        if lost_at is None:
            if cleared is not None:
                continue
            at = seen
        else:
            if created > lost_at + POWER_AFTER or (cleared is not None and cleared < lost_at):
                continue
            at = max(created, min(seen, lost_at))
        out.append(PowerSignal(shown_name(alert, group_id, "A UPS at the site"), "on_battery", store_time(at)))
    return out


async def hosts_at_source_sites(
    provider: str, org_ref: int, sites: Mapping[Any, tuple[str, Collection[int]]]
) -> dict[Any, set[int]]:
    """The inventory hosts at sites of one integration source. ``sites``:
    ``{key: (site name as the source has it, hosts known to be there)}``.

    They are the known ones, the source's own devices at the site, and
    whatever is placed at the same Geolocation site. When none of those is
    placed (the source may have no inventory host there at all), the
    Geolocation site with the site's name is taken to be it."""
    at_site: dict[str, set[int]] = defaultdict(set)
    for row in await db.list_source_site_hosts(provider, org_ref, [name for name, _ in sites.values()]):
        at_site[row["site"]].add(int(row["host_id"]))
    hosts = {key: set(own) | at_site.get(name, set()) for key, (name, own) in sites.items()}
    placed: dict[int, set[int]] = defaultdict(set)
    for row in await db.list_hosts_placed_with({h for found in hosts.values() for h in found}):
        placed[int(row["host_id"])].add(int(row["other_id"]))
    # A site that nothing places goes by its name.
    names = {
        key: str(sites[key][0] or "").strip().lower()
        for key, found in hosts.items()
        if not any(h in placed for h in found)
    }
    named: dict[str, set[int]] = defaultdict(set)
    for row in await db.list_hosts_at_named_sites(names.values()):
        named[row["name"]].add(int(row["host_id"]))
    for key, found in hosts.items():
        found.update(*[placed.get(h, set()) for h in found])
        found.update(named.get(names.get(key, ""), set()))
    return hosts
